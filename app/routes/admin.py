import os
import re
from datetime import datetime, timedelta
from io import StringIO

from flask import (Blueprint, render_template, redirect, url_for, flash, request,
                   Response, abort, send_from_directory)
from flask_login import login_required, current_user

from app import db, crypto
from app.audit import log_audit
from app.csv_utils import csv_response
from app.models import (User, Group, Holiday, InventoryItem, RecoveryCode,
                        Case, CaseState, CaseType, CaseCategory,
                        OrgSetting, RoutingRule, CaseStateTransition,
                        CaseStateHistory, LoginAttempt, OLAEvent,
                        EmailLog, EmailTemplate, AuthToken, Webhook,
                        SlaPolicy, EscalationRule, ScheduledReport,
                        InboundReview, Comment, CaseClock)
from app.forms import (GroupForm, UserGroupForm, CaseStateForm, HolidayForm,
                       InventoryItemForm, AdminPasswordResetForm,
                       CaseTypeForm, CaseCategoryForm, AdminEditUserForm,
                       AdminCreateUserForm, OrgSettingsForm, RoutingRuleForm,
                       StateTransitionForm, EmailTestForm, EmailTemplateForm)

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def admin_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            flash('Access denied')
            return redirect(url_for('cases.dashboard'))
        return f(*args, **kwargs)
    return decorated


@admin_bp.route('/groups')
@login_required
@admin_required
def list_groups():
    groups = Group.query.all()
    return render_template('admin/groups.html', groups=groups)


@admin_bp.route('/groups/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_group():
    form = GroupForm()
    staff_users = User.query.filter_by(is_staff=True).order_by(User.username).all()
    form.manager_id.choices = [(0, '— No manager —')] + [(u.id, u.username) for u in staff_users]
    if not form.is_submitted():
        form.business_hours_days.data = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']
        form.manager_id.data = 0
    if form.validate_on_submit():
        existing = Group.query.filter_by(name=form.name.data).first()
        if existing:
            flash('A group with that name already exists')
            return render_template('admin/group_form.html', form=form, title='Create Group')
        group = Group(
            name=form.name.data,
            description=form.description.data,
            hidden=form.hidden.data,
            business_hours_start=form.business_hours_start.data,
            business_hours_end=form.business_hours_end.data,
            business_hours_days=','.join(form.business_hours_days.data),
            business_timezone=(form.business_timezone.data or '').strip() or 'UTC',
            manager_id=form.manager_id.data if form.manager_id.data else None,
            ola_hours=form.ola_hours.data if form.ola_hours.data else 2.0
        )
        db.session.add(group)
        db.session.commit()
        log_audit('group_create', target_type='Group', target_id=group.id,
                  details=f'name="{group.name}"')
        flash(f'Group "{group.name}" created')
        return redirect(url_for('admin.list_groups'))
    return render_template('admin/group_form.html', form=form, title='Create Group')


@admin_bp.route('/groups/<int:group_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_group(group_id):
    group = Group.query.get_or_404(group_id)
    form = GroupForm(obj=group)
    staff_users = User.query.filter_by(is_staff=True).order_by(User.username).all()
    form.manager_id.choices = [(0, '— No manager —')] + [(u.id, u.username) for u in staff_users]
    if not form.is_submitted():
        form.business_hours_days.data = group.business_hours_days.split(',') if group.business_hours_days else []
        form.manager_id.data = group.manager_id or 0
    if form.validate_on_submit():
        duplicate = Group.query.filter(
            Group.name == form.name.data, Group.id != group_id
        ).first()
        if duplicate:
            flash('A group with that name already exists')
            return render_template('admin/group_form.html', form=form, title='Edit Group', group=group)
        group.name = form.name.data
        group.description = form.description.data
        group.hidden = form.hidden.data
        group.business_hours_start = form.business_hours_start.data
        group.business_hours_end = form.business_hours_end.data
        group.business_hours_days = ','.join(form.business_hours_days.data)
        group.business_timezone = (form.business_timezone.data or '').strip() or 'UTC'
        group.manager_id = form.manager_id.data if form.manager_id.data else None
        group.ola_hours = form.ola_hours.data if form.ola_hours.data else 2.0
        db.session.commit()
        log_audit('group_edit', target_type='Group', target_id=group.id,
                  details=f'name="{group.name}"')
        flash('Group updated')
        return redirect(url_for('admin.list_groups'))
    return render_template('admin/group_form.html', form=form, title='Edit Group', group=group)


def _group_reference_counts(group_id):
    """M13: every place a group is referenced, so deletes never hit an FK error."""
    return {
        'cases': Case.query.filter(db.or_(
            Case.assignment_group_id == group_id,
            Case.ola_group_id == group_id)).count(),
        'rules': RoutingRule.query.filter_by(group_id=group_id).count(),
        'ola_events': OLAEvent.query.filter_by(group_id=group_id).count(),
        # N1: inventory items are owned by a group and must be reassigned too.
        'inventory_items': InventoryItem.query.filter_by(
            group_id=group_id).count(),
    }


@admin_bp.route('/groups/<int:group_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_group(group_id):
    group = Group.query.get_or_404(group_id)
    if group.users:
        flash('Cannot delete a group that has members. Remove all members first.')
        return redirect(url_for('admin.view_group', group_id=group_id))
    counts = _group_reference_counts(group.id)
    if any(counts.values()):
        target_id = request.form.get('reassign_group_id', type=int)
        target = Group.query.get(target_id) if target_id else None
        if target is None or target.id == group.id:
            flash('That group is referenced by cases/history. Choose a different '
                  'group to reassign those references to before deleting.')
            return redirect(url_for('admin.view_group', group_id=group_id))
        moved = 0
        for case in Case.query.filter(db.or_(
                Case.assignment_group_id == group.id,
                Case.ola_group_id == group.id)).all():
            if case.assignment_group_id == group.id:
                case.assignment_group_id = target.id
            if case.ola_group_id == group.id:
                case.ola_group_id = target.id
            moved += 1
        for rule in RoutingRule.query.filter_by(group_id=group.id).all():
            rule.group_id = target.id
        for event in OLAEvent.query.filter_by(group_id=group.id).all():
            event.group_id = target.id
        for item in InventoryItem.query.filter_by(group_id=group.id).all():
            item.group_id = target.id
        counts['reassigned_to'] = target.name
        counts['cases_moved'] = moved
    log_audit('group_delete', target_type='Group', target_id=group.id,
              details=f'name="{group.name}" references={counts}')
    db.session.delete(group)
    db.session.commit()
    flash(f'Group "{group.name}" deleted')
    return redirect(url_for('admin.list_groups'))


@admin_bp.route('/groups/<int:group_id>')
@login_required
@admin_required
def view_group(group_id):
    group = Group.query.get_or_404(group_id)
    form = UserGroupForm()
    available_users = User.query.filter(
        ~User.groups.any(Group.id == group_id)
    ).order_by(User.username).all()
    form.user_id.choices = [(u.id, f'{u.username} ({u.email})') for u in available_users]
    other_groups = Group.query.filter(Group.id != group.id).order_by(Group.name).all()
    return render_template('admin/group_detail.html', group=group, form=form,
                           reference_counts=_group_reference_counts(group.id),
                           other_groups=other_groups)


# ---- N1: simplified inventory ----

def _inventory_group_choices():
    return [(g.id, g.name) for g in Group.query.order_by(Group.name).all()]


@admin_bp.route('/inventory')
@login_required
@admin_required
def list_inventory():
    group_id = request.args.get('group_id', type=int)
    query = InventoryItem.query.join(Group)
    if group_id:
        query = query.filter(InventoryItem.group_id == group_id)
    items = query.order_by(Group.name, InventoryItem.name).all()
    return render_template(
        'admin/inventory.html', items=items, form=InventoryItemForm(),
        groups=_inventory_group_choices(), selected_group_id=group_id)


@admin_bp.route('/inventory/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_inventory_item():
    form = InventoryItemForm()
    form.group_id.choices = _inventory_group_choices()
    if not form.group_id.choices:
        flash('Create a workgroup before adding inventory items.')
        return redirect(url_for('admin.list_inventory'))
    if form.validate_on_submit():
        name = form.name.data.strip()
        if InventoryItem.query.filter_by(name=name).first():
            flash('An inventory item with that name already exists')
            return render_template('admin/inventory_form.html', form=form,
                                   title='Add Inventory Item', item=None)
        item = InventoryItem(
            name=name, group_id=form.group_id.data,
            location=(form.location.data or '').strip() or None,
            notes=(form.notes.data or '').strip() or None,
            hidden=bool(form.hidden.data))
        db.session.add(item)
        db.session.commit()
        log_audit('inventory_item_create', target_type='InventoryItem',
                  target_id=item.id,
                  details=f'name="{item.name}" group_id={item.group_id}')
        flash(f'Inventory item "{item.name}" added')
        return redirect(url_for('admin.list_inventory'))
    return render_template('admin/inventory_form.html', form=form,
                           title='Add Inventory Item', item=None)


@admin_bp.route('/inventory/<int:item_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_inventory_item(item_id):
    item = InventoryItem.query.get_or_404(item_id)
    form = InventoryItemForm(obj=item)
    form.group_id.choices = _inventory_group_choices()
    if form.validate_on_submit():
        name = form.name.data.strip()
        duplicate = InventoryItem.query.filter(
            InventoryItem.name == name, InventoryItem.id != item.id).first()
        if duplicate:
            flash('An inventory item with that name already exists')
            return render_template('admin/inventory_form.html', form=form,
                                   title='Edit Inventory Item', item=item)
        item.name = name
        item.group_id = form.group_id.data
        item.location = (form.location.data or '').strip() or None
        item.notes = (form.notes.data or '').strip() or None
        item.hidden = bool(form.hidden.data)
        db.session.commit()
        log_audit('inventory_item_edit', target_type='InventoryItem',
                  target_id=item.id,
                  details=f'name="{item.name}" group_id={item.group_id}')
        flash('Inventory item updated')
        return redirect(url_for('admin.list_inventory'))
    return render_template('admin/inventory_form.html', form=form,
                           title='Edit Inventory Item', item=item)


@admin_bp.route('/inventory/<int:item_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_inventory_item(item_id):
    item = InventoryItem.query.get_or_404(item_id)
    linked_cases = Case.query.filter_by(inventory_item_id=item.id).all()
    for case in linked_cases:
        case.inventory_item_id = None
    details = (f'name="{item.name}" group_id={item.group_id} '
               f'cases_detached={len(linked_cases)}')
    db.session.delete(item)
    db.session.commit()
    log_audit('inventory_item_delete', target_type='InventoryItem',
              target_id=item_id, details=details)
    flash(f'Inventory item "{item.name}" deleted; '
          f'{len(linked_cases)} case link(s) cleared')
    return redirect(url_for('admin.list_inventory'))


# ---- M12: business calendar closures ----

@admin_bp.route('/holidays')
@login_required
@admin_required
def list_holidays():
    holidays = Holiday.query.order_by(Holiday.date.desc(), Holiday.id).all()
    group_names = {g.id: g.name for g in Group.query.all()}
    return render_template('admin/holidays.html', holidays=holidays,
                           group_names=group_names, form=HolidayForm())


@admin_bp.route('/holidays/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_holiday():
    form = HolidayForm()
    form.group_id.choices = [(0, 'All groups')] + [
        (g.id, g.name) for g in Group.query.order_by(Group.name).all()]
    if form.validate_on_submit():
        group_id = form.group_id.data or None
        existing = Holiday.query.filter_by(date=form.date.data,
                                           group_id=group_id).first()
        if existing:
            flash('A closure already exists for that date and scope')
            return render_template('admin/holiday_form.html', form=form,
                                   title='Add Closure')
        holiday = Holiday(date=form.date.data,
                          label=(form.label.data or '').strip(),
                          group_id=group_id)
        db.session.add(holiday)
        db.session.commit()
        log_audit('holiday_create', target_type='Holiday', target_id=holiday.id,
                  details=f'date={holiday.date} group_id={group_id}')
        flash(f'Closure on {holiday.date} added')
        return redirect(url_for('admin.list_holidays'))
    return render_template('admin/holiday_form.html', form=form,
                           title='Add Closure')


@admin_bp.route('/holidays/<int:holiday_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_holiday(holiday_id):
    holiday = Holiday.query.get_or_404(holiday_id)
    details = f'date={holiday.date} group_id={holiday.group_id}'
    db.session.delete(holiday)
    db.session.commit()
    log_audit('holiday_delete', target_type='Holiday', target_id=holiday_id,
              details=details)
    flash('Closure removed')
    return redirect(url_for('admin.list_holidays'))


@admin_bp.route('/groups/<int:group_id>/users/add', methods=['POST'])
@login_required
@admin_required
def add_user_to_group(group_id):
    group = Group.query.get_or_404(group_id)
    form = UserGroupForm()
    available_users = User.query.filter(
        ~User.groups.any(Group.id == group_id)
    ).order_by(User.username).all()
    form.user_id.choices = [(u.id, u.username) for u in available_users]
    if form.validate_on_submit():
        user = User.query.get(form.user_id.data)
        if user and user not in group.users:
            group.users.append(user)
            db.session.commit()
            log_audit('group_add_user', target_type='Group', target_id=group.id,
                      details=f'user="{user.username}"')
            flash(f'Added {user.username} to {group.name}')
    return redirect(url_for('admin.view_group', group_id=group_id))


@admin_bp.route('/groups/<int:group_id>/users/<int:user_id>/remove', methods=['POST'])
@login_required
@admin_required
def remove_user_from_group(group_id, user_id):
    group = Group.query.get_or_404(group_id)
    user = User.query.get_or_404(user_id)
    if user in group.users:
        group.users.remove(user)
        db.session.commit()
        log_audit('group_remove_user', target_type='Group', target_id=group.id,
                  details=f'user="{user.username}"')
        flash(f'Removed {user.username} from {group.name}')
    return redirect(url_for('admin.view_group', group_id=group_id))


@admin_bp.route('/groups/<int:group_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_group(group_id):
    group = Group.query.get_or_404(group_id)
    group.hidden = not group.hidden
    db.session.commit()
    status = 'hidden' if group.hidden else 'visible'
    log_audit('group_toggle', target_type='Group', target_id=group.id,
              details=f'hidden={group.hidden} name="{group.name}"')
    flash(f'Group "{group.name}" is now {status}')
    return redirect(url_for('admin.list_groups'))


def _open_assigned_cases(user_id):
    """M13: cases still being worked by a departing user."""
    return Case.query.filter(
        Case.assigned_to_id == user_id,
        Case.status != 'resolved',
        Case.deleted_at.is_(None),
    ).all()


def _active_admin_count(exclude_user_id=None):
    query = User.query.filter(User.is_admin.is_(True), User.is_active.is_(True))
    if exclude_user_id is not None:
        query = query.filter(User.id != exclude_user_id)
    return query.count()


@admin_bp.route('/users')
@login_required
@admin_required
def list_users():
    # M13: default to all accounts so existing links/bookmarks keep working;
    # the filter lets an admin isolate disabled accounts during offboarding.
    status = request.args.get('status', 'all')
    if status == 'active':
        users = User.query.filter(User.is_active.is_(True)).order_by(User.username).all()
    elif status == 'disabled':
        users = User.query.filter(User.is_active.is_(False)).order_by(User.username).all()
    else:
        status = 'all'
        users = User.query.order_by(User.username).all()
    targets = User.query.filter(
        User.is_active.is_(True), User.is_staff == True
    ).order_by(User.username).all()
    return render_template('admin/users.html', users=users, status=status,
                           reassign_targets=targets)


@admin_bp.route('/users/<int:user_id>/deactivate', methods=['POST'])
@login_required
@admin_required
def deactivate_user(user_id):
    """M13: block login and hand open work to an active colleague."""
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('You cannot deactivate your own account')
    elif not user.is_active:
        flash(f'{user.username} is already disabled')
    elif user.is_admin and _active_admin_count(user.id) == 0:
        flash('Cannot disable the last active administrator')
    else:
        target_id = request.form.get('reassign_to', type=int)
        target = User.query.get(target_id) if target_id else None
        if target and (not target.is_active or not target.is_staff
                       or target.id == user.id):
            target = None
        cases = _open_assigned_cases(user.id)
        for case in cases:
            case.assigned_to_id = target.id if target else None
        original_groups = len(user.groups)
        for group in list(user.groups):
            user.groups.remove(group)
        managed = [g for g in Group.query.filter_by(manager_id=user.id).all()]
        for group in managed:
            group.manager_id = None
        user.is_active = False
        user.disabled_at = datetime.utcnow()
        user.auth_version += 1
        AuthToken.query.filter_by(user_id=user.id).update(
            {'used_at': datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        destination = target.username if target else 'unassigned'
        log_audit(
            'user_deactivate', target_type='User', target_id=user.id,
            details=(f'username="{user.username}" reassigned={len(cases)} '
                     f'to="{destination}" groups_removed={original_groups} '
                     f'manager_cleared={len(managed)}'))
        flash(f'{user.username} disabled; {len(cases)} open case(s) '
              f'reassigned to {destination}')
    return redirect(url_for('admin.list_users', status='disabled'))


@admin_bp.route('/users/<int:user_id>/reactivate', methods=['POST'])
@login_required
@admin_required
def reactivate_user(user_id):
    """M13: restore access after an approved return."""
    user = User.query.get_or_404(user_id)
    if not user.is_active:
        user.is_active = True
        user.disabled_at = None
        # M4: reactivation also starts a fresh session version and revokes
        # any tokens issued before deactivation.
        user.auth_version += 1
        AuthToken.query.filter_by(user_id=user.id).update(
            {'used_at': datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        log_audit('user_reactivate', target_type='User', target_id=user.id,
                  details=f'username="{user.username}"')
        flash(f'{user.username} can log in again. Re-add group memberships if needed.')
    return redirect(url_for('admin.list_users', status='active'))


@admin_bp.route('/users/<int:user_id>/toggle-staff', methods=['POST'])
@login_required
@admin_required
def toggle_staff(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('You cannot change your own staff status')
        return redirect(url_for('admin.list_users'))
    user.is_staff = not user.is_staff
    db.session.commit()
    status = 'granted' if user.is_staff else 'removed'
    log_audit('user_toggle_staff', target_type='User', target_id=user.id,
              details=f'username="{user.username}" status={status}')
    flash(f'Staff access {status} for {user.username}')
    return redirect(url_for('admin.list_users'))


@admin_bp.route('/users/<int:user_id>/toggle-admin', methods=['POST'])
@login_required
@admin_required
def toggle_admin(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('You cannot change your own admin status')
        return redirect(url_for('admin.list_users'))
    user.is_admin = not user.is_admin
    db.session.commit()
    status = 'granted' if user.is_admin else 'removed'
    log_audit('user_toggle_admin', target_type='User', target_id=user.id,
              details=f'username="{user.username}" status={status}')
    flash(f'Admin access {status} for {user.username}')
    return redirect(url_for('admin.list_users'))


@admin_bp.route('/users/<int:user_id>')
@login_required
@admin_required
def view_user(user_id):
    user = User.query.get_or_404(user_id)
    all_groups = Group.query.order_by(Group.name).all()
    reassign_targets = User.query.filter(
        User.is_active.is_(True), User.is_staff == True, User.id != user.id
    ).order_by(User.username).all()
    return render_template('admin/user_detail.html', user=user,
                           all_groups=all_groups, reassign_targets=reassign_targets)


@admin_bp.route('/users/<int:user_id>/reset-password', methods=['GET', 'POST'])
@login_required
@admin_required
def reset_password(user_id):
    user = User.query.get_or_404(user_id)
    form = AdminPasswordResetForm()
    if form.validate_on_submit():
        # H9: admin-initiated resets also end any active sessions for that user.
        user.set_password(form.new_password.data)
        user.auth_version += 1
        # H10: a password reset clears the bound authenticator so an admin can
        # restore access after device loss; the action is audited below. Reset
        # links issued before the reset must not stay usable.
        RecoveryCode.query.filter_by(user_id=user.id).delete()
        AuthToken.query.filter_by(user_id=user.id).update(
            {'used_at': datetime.utcnow()}, synchronize_session=False)
        totp_cleared = bool(user.totp_secret)
        user.totp_secret = None
        user.totp_last_step = None
        # F3: force a password change on next login instead of emailing a
        # plaintext credential. Cleared in auth.change_password once set.
        user.force_password_reset = True
        db.session.commit()
        log_audit('user_reset_password', target_type='User', target_id=user.id,
                  details=f'username="{user.username}" force_reset=True '
                          f'totp_cleared={totp_cleared}')
        flash(f'Password reset for {user.username}; they must change it on next login.')
        return redirect(url_for('admin.view_user', user_id=user_id))
    return render_template('admin/reset_password.html', form=form, user=user)


@admin_bp.route('/users/<int:user_id>/disable-two-factor', methods=['POST'])
@login_required
@admin_required
def disable_two_factor(user_id):
    """H10: audited admin override for lost authenticator devices."""
    user = User.query.get_or_404(user_id)
    had_totp = bool(user.totp_secret)
    RecoveryCode.query.filter_by(user_id=user.id).delete()
    user.totp_secret = None
    user.totp_last_step = None
    db.session.commit()
    log_audit('user_disable_two_factor', target_type='User', target_id=user.id,
              details=f'username="{user.username}" had_totp={had_totp}')
    flash(f'Two-factor authentication disabled for {user.username}')
    return redirect(url_for('admin.view_user', user_id=user_id))


@admin_bp.route('/users/<int:user_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_user(user_id):
    user = User.query.get_or_404(user_id)
    form = AdminEditUserForm(obj=user)
    if not form.is_submitted():
        form.email_verified.data = user.email_verified_at is not None
    if form.validate_on_submit():
        if form.username.data != user.username and User.query.filter_by(username=form.username.data).first():
            flash('Username already taken')
            return render_template('admin/edit_user.html', form=form, user=user)
        from sqlalchemy import func
        if (form.email.data.lower() != user.email.lower()
                and User.query.filter(
                    func.lower(User.email) == form.email.data.lower()).first()):
            flash('Email already taken')
            return render_template('admin/edit_user.html', form=form, user=user)
        old_username, old_email = user.username, user.email
        old_verified = user.email_verified_at is not None
        user.username = form.username.data
        email_changed = form.email.data.lower() != user.email.lower()
        user.email = form.email.data
        # The admin controls verification directly. Checking the box marks the
        # address verified. Unchecking it forces verification again, which
        # blocks case submission until the user verifies or an admin rechecks.
        if form.email_verified.data:
            if not old_verified or email_changed:
                user.email_verified_at = datetime.utcnow()
        else:
            user.email_verified_at = None
        # Admin-mediated identity changes end old sessions and reset links.
        user.auth_version += 1
        AuthToken.query.filter_by(user_id=user.id).update(
            {'used_at': datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        new_verified = user.email_verified_at is not None
        log_audit('user_edit', target_type='User', target_id=user.id,
                  details=f'{old_username}->{user.username} ({old_email}->{user.email}) '
                          f'email_verified={old_verified}->{new_verified}')
        flash('User updated')
        return redirect(url_for('admin.view_user', user_id=user_id))
    return render_template('admin/edit_user.html', form=form, user=user)


@admin_bp.route('/users/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_user():
    form = AdminCreateUserForm()
    if form.validate_on_submit():
        if User.query.filter_by(username=form.username.data).first():
            flash('Username already taken')
            return render_template('admin/create_user.html', form=form)
        from sqlalchemy import func
        if User.query.filter(func.lower(User.email) == form.email.data.lower()).first():
            flash('Email already taken')
            return render_template('admin/create_user.html', form=form)
        user = User(
            username=form.username.data,
            email=form.email.data,
            email_verified_at=datetime.utcnow(),  # M19: admin vouchs for the address
            is_staff=form.is_staff.data,
            is_admin=form.is_admin.data
        )
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        log_audit('user_create', target_type='User', target_id=user.id,
                  details=f'username="{user.username}" staff={user.is_staff} admin={user.is_admin}')
        flash(f'User "{user.username}" created')
        return redirect(url_for('admin.list_users'))
    return render_template('admin/create_user.html', form=form)


@admin_bp.route('/users/<int:user_id>/groups/add', methods=['POST'])
@admin_bp.route('/users/<int:user_id>/groups/<int:group_id>/add', methods=['POST'])
@login_required
@admin_required
def add_group_to_user(user_id, group_id=None):
    """Add a group from the user detail page (form) or a direct URL."""
    if group_id is None:
        group_id = request.form.get('group_id', type=int)
    if not group_id:
        flash('Select a group to add')
        return redirect(url_for('admin.view_user', user_id=user_id))
    user = User.query.get_or_404(user_id)
    group = Group.query.get_or_404(group_id)
    if group not in user.groups:
        user.groups.append(group)
        db.session.commit()
        log_audit('user_add_group', target_type='User', target_id=user.id,
                  details=f'username="{user.username}" group="{group.name}"')
        flash(f'Added {user.username} to {group.name}')
    return redirect(url_for('admin.view_user', user_id=user_id))


@admin_bp.route('/users/<int:user_id>/groups/<int:group_id>/remove', methods=['POST'])
@login_required
@admin_required
def remove_group_from_user(user_id, group_id):
    user = User.query.get_or_404(user_id)
    group = Group.query.get_or_404(group_id)
    if group in user.groups:
        user.groups.remove(group)
        db.session.commit()
        log_audit('user_remove_group', target_type='User', target_id=user.id,
                  details=f'username="{user.username}" group="{group.name}"')
        flash(f'Removed {user.username} from {group.name}')
    return redirect(url_for('admin.view_user', user_id=user_id))


@admin_bp.route('/cases')
@login_required
@admin_required
def all_cases():
    return redirect(url_for('cases.all_cases'))


@admin_bp.route('/states')
@login_required
@admin_required
def list_states():
    states = CaseState.query.order_by(CaseState.sort_order).all()
    return render_template('admin/states.html', states=states)


@admin_bp.route('/states/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_state():
    form = CaseStateForm()
    if form.validate_on_submit():
        existing = CaseState.query.filter_by(name=form.name.data).first()
        if existing:
            flash('A state with that name already exists')
            return render_template('admin/state_form.html', form=form, title='Create State')
        state = CaseState(name=form.name.data, sort_order=form.sort_order.data,
                          pauses_sla=bool(form.pauses_sla.data))
        db.session.add(state)
        db.session.commit()
        log_audit('state_create', target_type='CaseState', target_id=state.id,
                  details=f'name="{state.name}" pauses_sla={state.pauses_sla}')
        flash(f'State "{state.name}" created')
        return redirect(url_for('admin.list_states'))
    return render_template('admin/state_form.html', form=form, title='Create State')


@admin_bp.route('/states/<int:state_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_state(state_id):
    state = CaseState.query.get_or_404(state_id)
    form = CaseStateForm(obj=state)
    if form.validate_on_submit():
        duplicate = CaseState.query.filter(
            CaseState.name == form.name.data, CaseState.id != state_id
        ).first()
        if duplicate:
            flash('A state with that name already exists')
            return render_template('admin/state_form.html', form=form, title='Edit State', state=state)
        state.name = form.name.data
        state.sort_order = form.sort_order.data
        state.pauses_sla = bool(form.pauses_sla.data)
        db.session.commit()
        log_audit('state_edit', target_type='CaseState', target_id=state.id,
                  details=(f'name="{state.name}" order={state.sort_order} '
                           f'pauses_sla={state.pauses_sla}'))
        flash('State updated')
        return redirect(url_for('admin.list_states'))
    return render_template('admin/state_form.html', form=form, title='Edit State', state=state)


@admin_bp.route('/states/<int:state_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_state(state_id):
    state = CaseState.query.get_or_404(state_id)
    cases_using = Case.query.filter_by(state_id=state_id).count()
    if cases_using:
        flash(f'Cannot delete "{state.name}" — {cases_using} case(s) are using it')
        return redirect(url_for('admin.list_states'))
    # M10: history and transition rules keep named/ID references to states.
    rules_using = CaseStateTransition.query.filter(db.or_(
        CaseStateTransition.from_state_id == state_id,
        CaseStateTransition.to_state_id == state_id)).count()
    history_using = CaseStateHistory.query.filter(db.or_(
        CaseStateHistory.from_state_id == state_id,
        CaseStateHistory.to_state_id == state_id)).count()
    if rules_using or history_using:
        flash(f'Cannot delete "{state.name}" — referenced by {rules_using} '
              f'transition rule(s) and {history_using} history row(s)')
        return redirect(url_for('admin.list_states'))
    log_audit('state_delete', target_type='CaseState', target_id=state.id,
              details=f'name="{state.name}"')
    db.session.delete(state)
    db.session.commit()
    flash('State deleted')
    return redirect(url_for('admin.list_states'))


@admin_bp.route('/states/<int:state_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_state(state_id):
    state = CaseState.query.get_or_404(state_id)
    state.hidden = not state.hidden
    db.session.commit()
    status = 'hidden' if state.hidden else 'visible'
    log_audit('state_toggle', target_type='CaseState', target_id=state.id,
              details=f'name="{state.name}" hidden={state.hidden}')
    flash(f'State "{state.name}" is now {status}')
    return redirect(url_for('admin.list_states'))


# ---- State transitions (M10) ----


def _transition_form_choices(form, rule=None):
    choices = [(0, 'Any state')] + [
        (s.id, s.name) for s in CaseState.query.order_by(CaseState.sort_order).all()
    ]
    form.from_state_id.choices = choices
    form.to_state_id.choices = choices
    # M10: only pre-fill from the stored rule on GET. On POST the submitted
    # values must win, otherwise edits (e.g. unchecking "enabled") are ignored.
    if rule is not None and request.method == 'GET':
        form.from_state_id.data = rule.from_state_id or 0
        form.to_state_id.data = rule.to_state_id or 0
        form.allowed_roles.data = rule.allowed_roles
        form.requires_reason.data = bool(rule.requires_reason)
        form.enabled.data = bool(rule.enabled)
        form.note.data = rule.note
    return form


def _transition_values(form):
    return {
        'from_state_id': form.from_state_id.data or None,
        'to_state_id': form.to_state_id.data or None,
        'allowed_roles': ','.join(
            r.strip() for r in form.allowed_roles.data.split(',') if r.strip()),
        'requires_reason': bool(form.requires_reason.data),
        'enabled': bool(form.enabled.data),
        'note': (form.note.data or '').strip() or None,
    }


@admin_bp.route('/transitions')
@login_required
@admin_required
def list_transitions():
    rules = CaseStateTransition.query.order_by(
        CaseStateTransition.from_state_id, CaseStateTransition.to_state_id,
        CaseStateTransition.id).all()
    return render_template('admin/transitions.html', rules=rules)


@admin_bp.route('/transitions/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_transition():
    form = _transition_form_choices(StateTransitionForm())
    if form.validate_on_submit():
        rule = CaseStateTransition(**_transition_values(form))
        db.session.add(rule)
        db.session.commit()
        log_audit('transition_create', target_type='CaseStateTransition',
                  target_id=rule.id, details=_transition_details(rule))
        flash('State transition rule created')
        return redirect(url_for('admin.list_transitions'))
    return render_template('admin/transition_form.html', form=form,
                           title='Create Transition Rule')


@admin_bp.route('/transitions/<int:rule_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_transition(rule_id):
    rule = CaseStateTransition.query.get_or_404(rule_id)
    form = _transition_form_choices(StateTransitionForm(obj=rule), rule)
    if form.validate_on_submit():
        for key, value in _transition_values(form).items():
            setattr(rule, key, value)
        db.session.commit()
        log_audit('transition_edit', target_type='CaseStateTransition',
                  target_id=rule.id, details=_transition_details(rule))
        flash('State transition rule updated')
        return redirect(url_for('admin.list_transitions'))
    return render_template('admin/transition_form.html', form=form,
                           title='Edit Transition Rule', rule=rule)


@admin_bp.route('/transitions/<int:rule_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_transition(rule_id):
    rule = CaseStateTransition.query.get_or_404(rule_id)
    details = _transition_details(rule)
    db.session.delete(rule)
    db.session.commit()
    log_audit('transition_delete', target_type='CaseStateTransition',
              target_id=rule_id, details=details)
    flash('State transition rule deleted')
    return redirect(url_for('admin.list_transitions'))


def _transition_details(rule):
    label = lambda state: state.name if state else 'Any'
    return (f'{label(rule.from_state)} -> {label(rule.to_state)} '
            f'roles={rule.allowed_roles} reason={rule.requires_reason} '
            f'enabled={rule.enabled}')


# ---- Routing Rules (H6) ----


def _routing_form_choices(form, rule=None):
    users = [(0, 'Any')] + [(u.id, u.username) for u in
                            User.query.filter(User.is_active.is_(True),
                                              User.is_staff == True)
                            .order_by(User.username).all()]
    groups = [(0, 'None')] + [(g.id, g.name) for g in
                              Group.query.order_by(Group.name).all()]
    form.submitter_id.choices = users
    form.assignee_id.choices = users
    form.group_id.choices = groups
    if rule is not None:
        form.submitter_id.data = rule.submitter_id or 0
        form.assignee_id.data = rule.assignee_id or 0
        form.group_id.data = rule.group_id or 0
    return form


def _routing_form_values(form):
    return {
        'name': form.name.data.strip(),
        'case_type': form.case_type.data.strip() or None,
        'category': form.category.data.strip() or None,
        'priority': form.priority.data or None,
        'submitter_id': form.submitter_id.data or None,
        'group_id': form.group_id.data or None,
        'assignee_id': form.assignee_id.data or None,
        'strategy': form.strategy.data if hasattr(form, 'strategy') else 'fixed',
        'precedence': form.precedence.data,
        'enabled': bool(form.enabled.data),
    }


@admin_bp.route('/routing')
@login_required
@admin_required
def list_routing_rules():
    rules = RoutingRule.query.order_by(
        RoutingRule.precedence, RoutingRule.id).all()
    return render_template('admin/routing.html', rules=rules)


@admin_bp.route('/routing/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_routing_rule():
    form = _routing_form_choices(RoutingRuleForm())
    if form.validate_on_submit():
        values = _routing_form_values(form)
        if RoutingRule.query.filter_by(name=values['name']).first():
            flash('A routing rule with that name already exists')
            return render_template('admin/routing_form.html', form=form,
                                   title='Create Routing Rule')
        rule = RoutingRule(**values)
        db.session.add(rule)
        db.session.commit()
        log_audit('routing_rule_create', target_type='RoutingRule',
                  target_id=rule.id, details=f'name="{rule.name}"')
        flash(f'Routing rule "{rule.name}" created')
        return redirect(url_for('admin.list_routing_rules'))
    return render_template('admin/routing_form.html', form=form,
                           title='Create Routing Rule')


@admin_bp.route('/routing/<int:rule_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_routing_rule(rule_id):
    rule = RoutingRule.query.get_or_404(rule_id)
    form = _routing_form_choices(RoutingRuleForm(obj=rule), rule)
    if form.validate_on_submit():
        values = _routing_form_values(form)
        duplicate = RoutingRule.query.filter(
            RoutingRule.name == values['name'], RoutingRule.id != rule_id).first()
        if duplicate:
            flash('A routing rule with that name already exists')
            return render_template('admin/routing_form.html', form=form,
                                   title='Edit Routing Rule', rule=rule)
        for key, value in values.items():
            setattr(rule, key, value)
        db.session.commit()
        log_audit('routing_rule_edit', target_type='RoutingRule',
                  target_id=rule.id, details=f'name="{rule.name}"')
        flash('Routing rule updated')
        return redirect(url_for('admin.list_routing_rules'))
    return render_template('admin/routing_form.html', form=form,
                           title='Edit Routing Rule', rule=rule)


@admin_bp.route('/routing/<int:rule_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_routing_rule(rule_id):
    rule = RoutingRule.query.get_or_404(rule_id)
    rule.enabled = not rule.enabled
    db.session.commit()
    log_audit('routing_rule_toggle', target_type='RoutingRule',
              target_id=rule.id,
              details=f'name="{rule.name}" enabled={rule.enabled}')
    flash(f'Routing rule "{rule.name}" is now '
          f'{"enabled" if rule.enabled else "disabled"}')
    return redirect(url_for('admin.list_routing_rules'))


@admin_bp.route('/routing/<int:rule_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_routing_rule(rule_id):
    rule = RoutingRule.query.get_or_404(rule_id)
    used = Case.query.filter_by(routing_rule_id=rule_id).count()
    if used:
        flash(f'Cannot delete "{rule.name}" — {used} case(s) reference it')
        return redirect(url_for('admin.list_routing_rules'))
    log_audit('routing_rule_delete', target_type='RoutingRule',
              target_id=rule.id, details=f'name="{rule.name}"')
    db.session.delete(rule)
    db.session.commit()
    flash('Routing rule deleted')
    return redirect(url_for('admin.list_routing_rules'))


# ---- Case Types ----

@admin_bp.route('/types')
@login_required
@admin_required
def list_types():
    types = CaseType.query.order_by(CaseType.sort_order).all()
    return render_template('admin/list_options.html',
                           title='Case Types', items=types,
                           create_url='admin.create_type',
                           edit_url='admin.edit_type',
                           delete_url='admin.delete_type',
                           label='type')


@admin_bp.route('/types/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_type():
    form = CaseTypeForm()
    if form.validate_on_submit():
        existing = CaseType.query.filter_by(name=form.name.data).first()
        if existing:
            flash('A type with that name already exists')
            return render_template('admin/option_form.html', form=form, title='Create Type', label='type')
        sla = 0
        if form.sla_hours.data:
            try:
                sla = float(form.sla_hours.data)
            except ValueError:
                pass
        item = CaseType(name=form.name.data, sort_order=form.sort_order.data, sla_hours=sla)
        db.session.add(item)
        db.session.commit()
        log_audit('type_create', target_type='CaseType', target_id=item.id,
                  details=f'name="{item.name}" sla_hours={sla}')
        flash(f'Type "{item.name}" created')
        return redirect(url_for('admin.list_types'))
    return render_template('admin/option_form.html', form=form, title='Create Type', label='type')


@admin_bp.route('/types/<int:item_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_type(item_id):
    item = CaseType.query.get_or_404(item_id)
    form = CaseTypeForm(obj=item)
    if form.validate_on_submit():
        dup = CaseType.query.filter(CaseType.name == form.name.data, CaseType.id != item_id).first()
        if dup:
            flash('A type with that name already exists')
            return render_template('admin/option_form.html', form=form, title='Edit Type', label='type', item=item)
        item.name = form.name.data
        item.sort_order = form.sort_order.data
        sla = 0
        if form.sla_hours.data:
            try:
                sla = float(form.sla_hours.data)
            except ValueError:
                pass
        item.sla_hours = sla
        db.session.commit()
        log_audit('type_edit', target_type='CaseType', target_id=item.id,
                  details=f'name="{item.name}" sla_hours={item.sla_hours}')
        flash('Type updated')
        return redirect(url_for('admin.list_types'))
    return render_template('admin/option_form.html', form=form, title='Edit Type', label='type', item=item)


@admin_bp.route('/types/<int:item_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_type(item_id):
    item = CaseType.query.get_or_404(item_id)
    in_use = Case.query.filter_by(case_type=item.name).count()
    if in_use:
        flash(f'Cannot delete "{item.name}" — {in_use} case(s) are using it')
        return redirect(url_for('admin.list_types'))
    log_audit('type_delete', target_type='CaseType', target_id=item.id,
              details=f'name="{item.name}"')
    db.session.delete(item)
    db.session.commit()
    flash('Type deleted')
    return redirect(url_for('admin.list_types'))


@admin_bp.route('/types/<int:item_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_type(item_id):
    item = CaseType.query.get_or_404(item_id)
    item.hidden = not item.hidden
    db.session.commit()
    status = 'hidden' if item.hidden else 'visible'
    log_audit('type_toggle', target_type='CaseType', target_id=item.id,
              details=f'name="{item.name}" hidden={item.hidden}')
    flash(f'Type "{item.name}" is now {status}')
    return redirect(url_for('admin.list_types'))


# ---- Case Categories ----

@admin_bp.route('/categories')
@login_required
@admin_required
def list_categories():
    items = CaseCategory.query.order_by(CaseCategory.sort_order).all()
    return render_template('admin/list_options.html',
                           title='Case Categories', items=items,
                           create_url='admin.create_category',
                           edit_url='admin.edit_category',
                           delete_url='admin.delete_category',
                           label='category')


@admin_bp.route('/categories/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_category():
    form = CaseCategoryForm()
    if form.validate_on_submit():
        existing = CaseCategory.query.filter_by(name=form.name.data).first()
        if existing:
            flash('A category with that name already exists')
            return render_template('admin/option_form.html', form=form, title='Create Category', label='category')
        item = CaseCategory(name=form.name.data, sort_order=form.sort_order.data)
        db.session.add(item)
        db.session.commit()
        log_audit('category_create', target_type='CaseCategory', target_id=item.id,
                  details=f'name="{item.name}"')
        flash(f'Category "{item.name}" created')
        return redirect(url_for('admin.list_categories'))
    return render_template('admin/option_form.html', form=form, title='Create Category', label='category')


@admin_bp.route('/categories/<int:item_id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_category(item_id):
    item = CaseCategory.query.get_or_404(item_id)
    form = CaseCategoryForm(obj=item)
    if form.validate_on_submit():
        dup = CaseCategory.query.filter(CaseCategory.name == form.name.data, CaseCategory.id != item_id).first()
        if dup:
            flash('A category with that name already exists')
            return render_template('admin/option_form.html', form=form, title='Edit Category', label='category', item=item)
        item.name = form.name.data
        item.sort_order = form.sort_order.data
        db.session.commit()
        log_audit('category_edit', target_type='CaseCategory', target_id=item.id,
                  details=f'name="{item.name}"')
        flash('Category updated')
        return redirect(url_for('admin.list_categories'))
    return render_template('admin/option_form.html', form=form, title='Edit Category', label='category', item=item)


@admin_bp.route('/categories/<int:item_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_category(item_id):
    item = CaseCategory.query.get_or_404(item_id)
    in_use = Case.query.filter_by(category=item.name).count()
    if in_use:
        flash(f'Cannot delete "{item.name}" — {in_use} case(s) are using it')
        return redirect(url_for('admin.list_categories'))
    log_audit('category_delete', target_type='CaseCategory', target_id=item.id,
              details=f'name="{item.name}"')
    db.session.delete(item)
    db.session.commit()
    flash('Category deleted')
    return redirect(url_for('admin.list_categories'))


@admin_bp.route('/categories/<int:item_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_category(item_id):
    item = CaseCategory.query.get_or_404(item_id)
    item.hidden = not item.hidden
    db.session.commit()
    status = 'hidden' if item.hidden else 'visible'
    log_audit('category_toggle', target_type='CaseCategory', target_id=item.id,
              details=f'name="{item.name}" hidden={item.hidden}')
    flash(f'Category "{item.name}" is now {status}')
    return redirect(url_for('admin.list_categories'))


# ---- Org Settings ----

@admin_bp.route('/settings', methods=['GET', 'POST'])
@login_required
@admin_required
def org_settings():
    org = OrgSetting.get()
    form = OrgSettingsForm(obj=org)
    if not form.is_submitted():
        form.business_hours_days.data = org.business_hours_days.split(',') if org.business_hours_days else []
    if form.validate_on_submit():
        org.business_hours_start = form.business_hours_start.data
        org.business_hours_end = form.business_hours_end.data
        org.business_hours_days = ','.join(form.business_hours_days.data)
        org.business_timezone = (form.business_timezone.data or '').strip() or 'UTC'
        org.smtp_server = form.smtp_server.data or ''
        if form.smtp_port.data:
            try:
                org.smtp_port = int(form.smtp_port.data)
            except ValueError:
                pass
        org.smtp_username = form.smtp_username.data or ''
        if form.smtp_password.data:
            # S6/L6: encrypt before storing; refuse plaintext when encryption
            # is explicitly required instead of silently degrading.
            try:
                org.smtp_password = crypto.encrypt_plaintext(
                    form.smtp_password.data)
            except RuntimeError as exc:
                db.session.rollback()
                flash(str(exc), 'error')
                return render_template('admin/settings.html', form=form)
        org.smtp_from_email = form.smtp_from_email.data or ''
        org.smtp_use_tls = form.smtp_use_tls.data
        # M7: retention window (0 disables the automatic purge).
        org.audit_retention_days = (form.audit_retention_days.data
                                    if form.audit_retention_days.data is not None
                                    else 365)
        # M8: deleted-case retention (0 disables the automatic purge).
        org.case_retention_days = (form.case_retention_days.data
                                   if form.case_retention_days.data is not None
                                   else 365)
        db.session.commit()
        log_audit('org_settings_update', target_type='OrgSetting', target_id=org.id,
                  details=(f'smtp_server="{org.smtp_server}" tls={org.smtp_use_tls} '
                           f'audit_retention_days={org.audit_retention_days} '
                           f'case_retention_days={org.case_retention_days}'))
        flash('Organization settings updated')
        return redirect(url_for('admin.org_settings'))
    return render_template('admin/settings.html', form=form)


# ---- Retrieval diagnostics (M16) ----

@admin_bp.route('/retrieval')
@login_required
@admin_required
def retrieval_diagnostics():
    """Admin-only probe showing RAG corpus size, caps, scores and sources."""
    from app import knowledge
    q = request.args.get('q', '').strip()
    bundle = knowledge.retrieve(
        q, user=current_user, include_cases=True, limit=10) if q else {
            'context': '', 'sources': [], 'results': [],
            'diagnostics': {'query': '', 'terms': [], 'article_candidates': 0,
                            'articles_indexed': 0, 'case_candidates': 0,
                            'cases_indexed': 0, 'results': []},
        }
    return render_template('admin/retrieval.html', q=q, bundle=bundle)


# ---- Email delivery tools (M18/L6) ----

@admin_bp.route('/email/test', methods=['GET', 'POST'])
@login_required
@admin_required
def email_test():
    from app.email import send_test_email
    form = EmailTestForm()
    result = None
    if form.validate_on_submit():
        delivered, status = send_test_email(form.recipient.data)
        result = {'delivered': delivered, 'status': status}
        log_audit('email_test', target_type='OrgSetting',
                  details=f'to={form.recipient.data} status={status}')
        flash('Test email sent' if delivered else
              f'Test email was not delivered (status: {status})',
              'success' if delivered else 'error')
    return render_template('admin/email_test.html', form=form, result=result)


@admin_bp.route('/email/outbox')
@login_required
@admin_required
def email_outbox():
    query = EmailLog.query
    status = request.args.get('status', '').strip()
    recipient = request.args.get('recipient', '').strip()
    if status:
        query = query.filter(EmailLog.status == status)
    if recipient:
        query = query.filter(EmailLog.recipient.like(f'%{recipient}%'))
    try:
        page = max(1, int(request.args.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    logs = query.order_by(EmailLog.sent_date.desc()).paginate(
        page=page, per_page=25, error_out=False)
    return render_template('admin/email_outbox.html', logs=logs,
                           status=status, recipient=recipient)


@admin_bp.route('/email/outbox/<int:log_id>/resend', methods=['POST'])
@login_required
@admin_required
def email_resend(log_id):
    from app.email import send_email_result
    log = EmailLog.query.get_or_404(log_id)
    delivered, status = send_email_result(
        log.recipient, log.subject, log.body, case_id=log.case_id)
    flash('Email resent' if delivered else f'Resend failed ({status})',
          'success' if delivered else 'error')
    log_audit('email_resend', target_type='EmailLog', target_id=log_id,
              details=f'status={status}')
    return redirect(url_for('admin.email_outbox'))


@admin_bp.route('/email/templates')
@login_required
@admin_required
def email_templates():
    templates = EmailTemplate.query.order_by(EmailTemplate.name).all()
    return render_template('admin/email_templates.html', templates=templates)


@admin_bp.route('/email/templates/create', methods=['GET', 'POST'])
@login_required
@admin_required
def email_template_create():
    form = EmailTemplateForm()
    if form.validate_on_submit():
        if EmailTemplate.query.filter_by(name=form.name.data).first():
            flash('A template with that name already exists', 'error')
        else:
            db.session.add(EmailTemplate(
                name=form.name.data.strip(), subject=form.subject.data,
                body=form.body.data))
            db.session.commit()
            flash('Email template created')
            return redirect(url_for('admin.email_templates'))
    return render_template('admin/email_template_form.html', form=form,
                           template=None)


@admin_bp.route('/email/templates/<int:template_id>/edit',
                methods=['GET', 'POST'])
@login_required
@admin_required
def email_template_edit(template_id):
    template = EmailTemplate.query.get_or_404(template_id)
    form = EmailTemplateForm(obj=template)
    if form.validate_on_submit():
        clash = EmailTemplate.query.filter(
            EmailTemplate.name == form.name.data,
            EmailTemplate.id != template.id).first()
        if clash:
            flash('A template with that name already exists', 'error')
        else:
            template.name = form.name.data.strip()
            template.subject = form.subject.data
            template.body = form.body.data
            db.session.commit()
            flash('Email template updated')
            return redirect(url_for('admin.email_templates'))
    return render_template('admin/email_template_form.html', form=form,
                           template=template)


@admin_bp.route('/email/templates/<int:template_id>/delete',
                methods=['POST'])
@login_required
@admin_required
def email_template_delete(template_id):
    template = EmailTemplate.query.get_or_404(template_id)
    db.session.delete(template)
    db.session.commit()
    flash('Email template deleted')
    return redirect(url_for('admin.email_templates'))


@admin_bp.route('/email/templates/<int:template_id>/preview')
@login_required
@admin_required
def email_template_preview(template_id):
    template = EmailTemplate.query.get_or_404(template_id)
    from jinja2 import Template
    try:
        subject = Template(template.subject).render(
            case_id=123, title='Example case', recipient='user@example.com')
        body = Template(template.body).render(
            case_id=123, title='Example case', recipient='user@example.com')
    except Exception as exc:
        subject, body = 'Preview error', str(exc)
    return render_template('admin/email_template_preview.html',
                           template=template, subject=subject, body=body)


_AUDIT_FILTER_ARGS = ('action', 'target', 'actor', 'date_from', 'date_to')


def _audit_filters():
    """Non-empty filter values, reused by the view, pagination and export."""
    return {arg: request.args.get(arg, '').strip() for arg in _AUDIT_FILTER_ARGS
            if (request.args.get(arg) or '').strip()}


def _parse_audit_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d')
    except (TypeError, ValueError):
        return None


def _audit_query():
    """M7: one filter builder shared by the audit view and its CSV export."""
    from app.models import AuditLog

    query = AuditLog.query
    for arg, column in (
        ('action', AuditLog.action),
        ('target', AuditLog.target_type),
        ('actor', AuditLog.actor_name),
    ):
        value = (request.args.get(arg) or '').strip()
        if value:
            query = query.filter(column.ilike(f'%{value}%'))

    date_from = _parse_audit_date(request.args.get('date_from'))
    if date_from:
        query = query.filter(AuditLog.timestamp >= date_from)
    date_to = _parse_audit_date(request.args.get('date_to'))
    if date_to:
        # Include the whole end day, not just midnight.
        query = query.filter(AuditLog.timestamp < date_to + timedelta(days=1))
    return query


@admin_bp.route('/audit-log')
@login_required
@admin_required
def list_audit_log():
    """F2/M7: read-only, filterable, paginated audit trail."""
    from app.models import AuditLog

    filters = _audit_filters()
    page = max(1, request.args.get('page', 1, type=int) or 1)
    result = (_audit_query()
              .order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
              .paginate(page=page, per_page=50, error_out=False))

    def page_url(number):
        params = dict(filters)
        params['page'] = number
        return url_for('admin.list_audit_log', **params)

    actions = (
        db.session.query(AuditLog.action)
        .distinct()
        .order_by(AuditLog.action.asc())
        .all()
    )

    return render_template(
        'admin/audit_log.html', logs=result.items, pagination=result,
        page_url=page_url, filter_args=filters,
        action_filter=filters.get('action', ''),
        target_filter=filters.get('target', ''),
        actor_filter=filters.get('actor', ''),
        date_from_filter=filters.get('date_from', ''),
        date_to_filter=filters.get('date_to', ''),
        action_choices=[a[0] for a in actions],
    )


@admin_bp.route('/audit-log/export')
@login_required
@admin_required
def export_audit_log():
    """F2: download the audit trail as CSV."""
    import csv

    from app.models import AuditLog

    query = _audit_query()  # M7: same filters as the on-screen view.

    rows = [['timestamp', 'action', 'actor', 'target_type', 'target_id', 'details']]
    for log in query.order_by(AuditLog.timestamp.asc()).all():
        ts = (log.timestamp or datetime.utcnow()).strftime('%Y-%m-%d %H:%M:%S')
        rows.append([ts, log.action, log.actor_name or '', log.target_type or '',
                     log.target_id or '', log.details or ''])

    return csv_response(rows, 'audit_log.csv')


# ---- M7: audit retention + login history -------------------------------


@admin_bp.route('/audit-log/retention', methods=['GET', 'POST'])
@login_required
@admin_required
def audit_retention():
    """Preview and run the export-before-purge of expired audit rows."""
    from app.audit_retention import (cutoff_for, eligible_logs, export_dir,
                                     purge_old_logs, retention_days)

    days = retention_days()
    cutoff = cutoff_for(days)
    count = eligible_logs(cutoff).count() if days else 0
    archives = []
    try:
        archives = sorted(
            (name for name in os.listdir(export_dir())
             if name.startswith('audit_export_') and name.endswith('.csv')),
            reverse=True)
    except OSError:
        pass

    if request.method == 'POST':
        if not request.form.get('confirm'):
            flash('Confirm the purge before continuing', 'error')
            return redirect(url_for('admin.audit_retention'))
        purged, path = purge_old_logs(actor_name=current_user.username)
        if purged:
            flash(f'Exported and purged {purged} audit row(s): '
                  f'{os.path.basename(path)}')
        else:
            flash('No audit rows were eligible for purging')
        return redirect(url_for('admin.audit_retention'))

    return render_template('admin/audit_retention.html', days=days,
                           cutoff=cutoff, count=count, archives=archives)


@admin_bp.route('/audit-log/exports/<filename>')
@login_required
@admin_required
def download_audit_export(filename):
    """Download a previously generated audit archive (M7)."""
    if not re.fullmatch(r'audit_export_\d{8}_\d{12}\.csv', filename):
        abort(404)
    from app.audit_retention import export_dir

    return send_from_directory(export_dir(), filename, as_attachment=True,
                               mimetype='text/csv')


_LOGIN_FILTER_ARGS = ('username', 'ip', 'result', 'date_from', 'date_to')


def _login_filters():
    return {arg: request.args.get(arg, '').strip()
            for arg in _LOGIN_FILTER_ARGS if (request.args.get(arg) or '').strip()}


def _login_query():
    """Shared filter builder for the login-history view and CSV export."""
    filters = _login_filters()
    query = LoginAttempt.query
    for arg, column in (('username', LoginAttempt.username),
                        ('ip', LoginAttempt.ip)):
        value = filters.get(arg)
        if value:
            query = query.filter(column.ilike(f'%{value}%'))
    result = filters.get('result')
    if result in ('success', 'failure'):
        query = query.filter(LoginAttempt.success.is_(result == 'success'))
    date_from = _parse_audit_date(filters.get('date_from'))
    if date_from:
        query = query.filter(LoginAttempt.timestamp >= date_from)
    date_to = _parse_audit_date(filters.get('date_to'))
    if date_to:
        query = query.filter(LoginAttempt.timestamp < date_to + timedelta(days=1))
    return query


@admin_bp.route('/login-history')
@login_required
@admin_required
def login_history():
    """M7: admin-visible login attempts (successes and failures)."""
    filters = _login_filters()
    page = max(1, request.args.get('page', 1, type=int) or 1)
    result = (_login_query()
              .order_by(LoginAttempt.timestamp.desc(), LoginAttempt.id.desc())
              .paginate(page=page, per_page=50, error_out=False))

    def page_url(number):
        params = dict(filters)
        params['page'] = number
        return url_for('admin.login_history', **params)

    return render_template(
        'admin/login_history.html', attempts=result.items, pagination=result,
        page_url=page_url, filter_args=filters,
        username_filter=filters.get('username', ''), ip_filter=filters.get('ip', ''),
        result_filter=filters.get('result', ''),
        date_from_filter=filters.get('date_from', ''),
        date_to_filter=filters.get('date_to', ''))


@admin_bp.route('/login-history/export')
@login_required
@admin_required
def export_login_history():
    """M7: export exactly the login rows shown by the filtered view."""
    rows = [['timestamp', 'username', 'ip', 'result']]
    for attempt in _login_query().order_by(LoginAttempt.timestamp.asc()).all():
        rows.append([
            (attempt.timestamp or datetime.utcnow()).strftime('%Y-%m-%d %H:%M:%S'),
            attempt.username or '', attempt.ip,
            'success' if attempt.success else 'failure'])
    return csv_response(rows, 'login_history.csv')


@admin_bp.route('/webhooks', methods=['GET', 'POST'])
@login_required
@admin_required
def webhooks():
    from app.webhooks import EVENT_NAMES
    if request.method == 'POST':
        url = (request.form.get('url') or '').strip()
        if not (url.startswith('http://') or url.startswith('https://')):
            flash('Webhook URL must start with http:// or https://')
            return redirect(url_for('admin.webhooks'))
        events = request.form.getlist('events') or ['*']
        secret = (request.form.get('secret') or '').strip() or os.urandom(24).hex()
        hook = Webhook(url=url[:500], secret=secret[:200],
                       events=','.join(events)[:500],
                       created_by_id=current_user.id)
        db.session.add(hook)
        db.session.commit()
        log_audit('webhook_create', target_type='Webhook', target_id=hook.id,
                  details=f'url={hook.url} events={hook.events}')
        flash('Webhook created')
        return redirect(url_for('admin.webhooks'))
    hooks = Webhook.query.order_by(Webhook.id.desc()).all()
    return render_template('admin/webhooks.html', hooks=hooks,
                           event_names=EVENT_NAMES)


@admin_bp.route('/webhooks/<int:hook_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_webhook(hook_id):
    hook = Webhook.query.get_or_404(hook_id)
    hook.enabled = not hook.enabled
    db.session.commit()
    flash('Webhook updated')
    return redirect(url_for('admin.webhooks'))


@admin_bp.route('/webhooks/<int:hook_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_webhook(hook_id):
    hook = Webhook.query.get_or_404(hook_id)
    db.session.delete(hook)
    db.session.commit()
    log_audit('webhook_delete', target_type='Webhook', target_id=hook_id,
              details=f'url={hook.url}')
    flash('Webhook deleted')
    return redirect(url_for('admin.webhooks'))


@admin_bp.route('/sla-policies', methods=['GET', 'POST'])
@login_required
@admin_required
def sla_policies():
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()[:100]
        try:
            hours = float(request.form.get('hours') or 0)
        except ValueError:
            hours = 0
        if not name or hours <= 0:
            flash('A policy name and positive hours are required')
            return redirect(url_for('admin.sla_policies'))
        policy = SlaPolicy(
            name=name, hours=hours,
            case_type=(request.form.get('case_type') or '').strip() or None,
            priority=(request.form.get('priority') or '').strip().upper() or None,
            service_tier=(request.form.get('service_tier') or '').strip() or None,
            customer_email=(request.form.get('customer_email') or '').strip() or None,
            enabled=True)
        db.session.add(policy)
        db.session.commit()
        log_audit('sla_policy_create', target_type='SlaPolicy',
                  target_id=policy.id, details=f'name="{name}" hours={hours}')
        flash('SLA policy created')
        return redirect(url_for('admin.sla_policies'))
    policies = SlaPolicy.query.order_by(SlaPolicy.id.desc()).all()
    return render_template('admin/sla_policies.html', policies=policies,
                           priorities=Case.PRIORITY_LEVELS)


@admin_bp.route('/sla-policies/<int:policy_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_sla_policy(policy_id):
    policy = SlaPolicy.query.get_or_404(policy_id)
    db.session.delete(policy)
    db.session.commit()
    flash('SLA policy deleted')
    return redirect(url_for('admin.sla_policies'))


@admin_bp.route('/escalation-rules', methods=['GET', 'POST'])
@login_required
@admin_required
def escalation_rules():
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()[:100]
        try:
            threshold = float(request.form.get('threshold_pct') or 100)
        except ValueError:
            threshold = 100
        role = request.form.get('recipient_role') or 'group_manager'
        if role not in ('group_manager', 'admin', 'assignee', 'group_members'):
            role = 'group_manager'
        if not name:
            flash('A rule name is required')
            return redirect(url_for('admin.escalation_rules'))
        rule = EscalationRule(name=name, threshold_pct=max(1.0, threshold),
                              recipient_role=role, enabled=True)
        db.session.add(rule)
        db.session.commit()
        log_audit('escalation_rule_create', target_type='EscalationRule',
                  target_id=rule.id, details=f'name="{name}"')
        flash('Escalation rule created')
        return redirect(url_for('admin.escalation_rules'))
    rules = EscalationRule.query.order_by(EscalationRule.threshold_pct).all()
    return render_template('admin/escalation_rules.html', rules=rules)


@admin_bp.route('/escalation-rules/<int:rule_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_escalation_rule(rule_id):
    rule = EscalationRule.query.get_or_404(rule_id)
    db.session.delete(rule)
    db.session.commit()
    flash('Escalation rule deleted')
    return redirect(url_for('admin.escalation_rules'))


@admin_bp.route('/scheduled-reports', methods=['GET', 'POST'])
@login_required
@admin_required
def scheduled_reports():
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()[:100]
        recipient = (request.form.get('recipient') or '').strip()
        if not name or '@' not in recipient:
            flash('Name and a valid recipient email are required')
            return redirect(url_for('admin.scheduled_reports'))
        frequency = request.form.get('frequency') or 'daily'
        if frequency not in ('daily', 'weekly', 'monthly'):
            frequency = 'daily'
        report = ScheduledReport(
            name=name, recipient=recipient[:320],
            filters=(request.form.get('filters') or '').strip()[:2000],
            frequency=frequency, created_by_id=current_user.id)
        db.session.add(report)
        db.session.commit()
        log_audit('scheduled_report_create', target_type='ScheduledReport',
                  target_id=report.id, details=f'name="{name}"')
        flash('Scheduled report created')
        return redirect(url_for('admin.scheduled_reports'))
    reports = ScheduledReport.query.order_by(ScheduledReport.id.desc()).all()
    return render_template('admin/scheduled_reports.html', reports=reports)


@admin_bp.route('/scheduled-reports/<int:report_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_scheduled_report(report_id):
    report = ScheduledReport.query.get_or_404(report_id)
    db.session.delete(report)
    db.session.commit()
    flash('Scheduled report deleted')
    return redirect(url_for('admin.scheduled_reports'))


@admin_bp.route('/scheduled-reports/<int:report_id>/run', methods=['POST'])
@login_required
@admin_required
def run_scheduled_report_now(report_id):
    report = ScheduledReport.query.get_or_404(report_id)
    from app.scheduler import send_scheduled_report
    ok = send_scheduled_report(report, force=True)
    flash('Report sent' if ok else 'Report could not be sent',
          'success' if ok else 'error')
    return redirect(url_for('admin.scheduled_reports'))


@admin_bp.route('/inbound-review')
@login_required
@admin_required
def inbound_reviews():
    status = request.args.get('status', 'pending')
    query = InboundReview.query
    if status in ('pending', 'dismissed', 'linked'):
        query = query.filter_by(status=status)
    else:
        status = 'all'
    reviews = query.order_by(InboundReview.created_at.desc()).limit(200).all()
    return render_template('admin/inbound_reviews.html', reviews=reviews,
                           status=status)


@admin_bp.route('/inbound-review/<int:review_id>/dismiss', methods=['POST'])
@login_required
@admin_required
def dismiss_inbound_review(review_id):
    review = InboundReview.query.get_or_404(review_id)
    review.status = 'dismissed'
    db.session.commit()
    flash('Message dismissed')
    return redirect(url_for('admin.inbound_reviews'))


@admin_bp.route('/inbound-review/<int:review_id>/link', methods=['POST'])
@login_required
@admin_required
def link_inbound_review(review_id):
    review = InboundReview.query.get_or_404(review_id)
    case_id = request.form.get('case_id', type=int)
    case = Case.query.filter_by(id=case_id, deleted_at=None).first()
    if case is None:
        flash('Select a valid case')
        return redirect(url_for('admin.inbound_reviews'))
    content = (f'Inbound email from {review.sender or "unknown"}: '
               f'{review.subject}\n\n{review.body}')
    db.session.add(Comment(content=content, case_id=case.id,
                           user_id=current_user.id, is_internal=True))
    review.status = 'linked'
    review.case_id = case.id
    db.session.commit()
    log_audit('inbound_review_link', target_type='InboundReview',
              target_id=review.id, details=f'case_id={case.id}')
    flash(f'Message linked to case #{case.id}')
    return redirect(url_for('admin.inbound_reviews'))


@admin_bp.route('/workload')
@login_required
def workload():
    """Staff workload view: open, breached, and unassigned counts."""
    if not current_user.is_staff:
        flash('Access denied')
        return redirect(url_for('cases.dashboard'))
    allowed_group_ids = ([g.id for g in Group.query.all()]
                         if current_user.is_admin else
                         [g.id for g in current_user.groups])
    staff = User.query.filter(User.is_staff == True,
                              User.is_active.is_(True)).order_by(User.username).all()
    if not current_user.is_admin:
        staff = [u for u in staff
                 if any(g.id in allowed_group_ids for g in u.groups)]
    rows = []
    for member in staff:
        open_count = Case.query.filter(
            Case.assigned_to_id == member.id, Case.status != 'resolved',
            Case.deleted_at.is_(None)).count()
        breached = Case.query.filter(
            Case.assigned_to_id == member.id, Case.status != 'resolved',
            Case.deleted_at.is_(None),
            db.or_(Case.sla_status == 'red', Case.ola_status == 'red')).count()
        rows.append({'user': member, 'open': open_count, 'breached': breached})
    rows.sort(key=lambda r: (r['open'], r['user'].username))
    unassigned = Case.query.filter(
        Case.assigned_to_id.is_(None), Case.status != 'resolved',
        Case.deleted_at.is_(None),
        Case.assignment_group_id.in_(allowed_group_ids) if allowed_group_ids else db.false()).count()
    return render_template('admin/workload.html', rows=rows,
                           unassigned=unassigned)
