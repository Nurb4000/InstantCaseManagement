from datetime import datetime
from flask_login import UserMixin
from sqlalchemy.ext.hybrid import hybrid_property
from werkzeug.security import generate_password_hash, check_password_hash
from app import db


user_groups = db.Table('user_groups',
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True),
    db.Column('group_id', db.Integer, db.ForeignKey('group.id'), primary_key=True)
)

case_tags = db.Table('case_tags',
    db.Column('case_id', db.Integer, db.ForeignKey('case.id', ondelete='CASCADE'),
              primary_key=True),
    db.Column('tag_id', db.Integer, db.ForeignKey('tag.id', ondelete='CASCADE'),
              primary_key=True)
)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    # M19: self-registered accounts must confirm control of this address
    # before submitting cases. Admin-created and pre-existing users are trusted
    # (the migration backfills a timestamp for them).
    email_verified_at = db.Column(db.DateTime, nullable=True)
    password_hash = db.Column(db.String(128), nullable=False)
    # H11: admin implies staff. The stored flag is still named `is_staff`, but
    # reading/writing/filtering through the hybrid property keeps every route,
    # query and template on the same policy without a data migration.
    _is_staff = db.Column('is_staff', db.Boolean, default=False)
    is_admin = db.Column(db.Boolean, default=False)
    # M13: offboarding. Disabled users cannot authenticate and existing
    # sessions stop resolving to a user; roles are retained so a temporary
    # deactivation can be undone without rebuilding access.
    is_active = db.Column(db.Boolean, default=True, nullable=False,
                          server_default='1', index=True)
    disabled_at = db.Column(db.DateTime, nullable=True)
    # F3: set by admin password reset; forces the user to choose a new password
    # on next login (we never email a plaintext credential). Cleared once they
    # change their password via /change_password.
    force_password_reset = db.Column(db.Boolean, default=False)
    # F10: TOTP provisioning secret (RFC 6238). NULL/empty means two-factor is
    # disabled for this user and login proceeds after the password alone.
    totp_secret = db.Column(db.String(32), nullable=True)
    # M20: highest TOTP counter already used to authenticate. Codes from the
    # same 30-second step cannot be replayed on another login attempt.
    totp_last_step = db.Column(db.Integer, nullable=True)
    # H9: bumped when a password is reset so every previously issued session
    # stops resolving (load_user compares it with the value captured at login).
    auth_version = db.Column(db.Integer, nullable=False, default=0,
                             server_default='0')
    # M3: per-user notification channels. NULL notify_events means "all types";
    # a comma-separated list opts into only those event types.
    notify_in_app = db.Column(db.Boolean, default=True, nullable=False)
    notify_email = db.Column(db.Boolean, default=True, nullable=False)
    notify_events = db.Column(db.Text, nullable=True)
    # Display preferences: dark/light/high_contrast and optional IANA timezone.
    theme = db.Column(db.String(20), nullable=False, default='dark',
                      server_default='dark')
    timezone = db.Column(db.String(64), nullable=True)

    groups = db.relationship('Group', secondary=user_groups, back_populates='users', lazy='select')
    managed_group = db.relationship('Group', back_populates='manager', lazy='select', uselist=False, foreign_keys='Group.manager_id')
    cases = db.relationship('Case', back_populates='user', lazy=True, foreign_keys='Case.user_id')
    assigned_cases = db.relationship('Case', back_populates='assigned_to', lazy=True, foreign_keys='Case.assigned_to_id')
    # F7: in-app notifications addressed to this user (assignments, breaches).
    notifications = db.relationship(
        'Notification', back_populates='recipient',
        foreign_keys='Notification.recipient_id', lazy='select')

    @hybrid_property
    def is_staff(self):
        return bool(self._is_staff) or bool(self.is_admin)

    @is_staff.expression
    def is_staff(cls):
        return db.or_(cls._is_staff.is_(True), cls.is_admin.is_(True))

    @is_staff.setter
    def is_staff(self, value):
        self._is_staff = value

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f'<User {self.username}>'


class CaptchaChallenge(db.Model):
    """M20: server-side CAPTCHA answers; the client session holds only an ID."""
    __tablename__ = 'captcha_challenge'

    id = db.Column(db.String(48), primary_key=True)
    question = db.Column(db.String(64), nullable=False)
    answer_hash = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False,
                           index=True)
    used_at = db.Column(db.DateTime, nullable=True)


class RecoveryCode(db.Model):
    """H10: TOTP backup codes. Only hashes are persisted; each code is single-use."""
    __tablename__ = 'recovery_code'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    code_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])


class AuthToken(db.Model):
    """H9/M19: single-use, short-lived auth tokens (only SHA-256 hashes stored).

    ``purpose`` separates password resets from email verification so a token
    minted for one flow can never be redeemed by the other.
    """
    __tablename__ = 'auth_token'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    purpose = db.Column(db.String(32), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])

    def __repr__(self):
        return f'<AuthToken {self.purpose} user={self.user_id}>'


class LoginAttempt(db.Model):
    """S4: audit trail for logins used to drive per-IP progressive delay.

    Rows are bounded (see prune_login_attempts) to avoid unbounded growth.
    """

    __tablename__ = 'login_attempt'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=True)
    ip = db.Column(db.String(45), nullable=False)
    success = db.Column(db.Boolean, nullable=False, default=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    def __repr__(self):
        return f'<LoginAttempt {self.username or "?"} {self.ip} {self.success}>'


class AuditLog(db.Model):
    """F2: immutable audit trail for administrative actions.

    One row per admin action (user/group/state/type/category/settings changes).
    The actor's username is snapshotted so the row survives deletion of the
    user, and target_id is stored so the log remains meaningful even if the
    affected record is later removed.
    """

    __tablename__ = 'audit_log'

    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(50), nullable=False, index=True)
    target_type = db.Column(db.String(50), nullable=True)
    target_id = db.Column(db.Integer, nullable=True)
    actor_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    actor_name = db.Column(db.String(80), nullable=True)
    details = db.Column(db.Text, nullable=True)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    actor = db.relationship('User', foreign_keys=[actor_user_id])

    def __repr__(self):
        return f'<AuditLog {self.action} by {self.actor_name or "?"}>'


class Group(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    hidden = db.Column(db.Boolean, default=False)
    business_hours_start = db.Column(db.Integer, default=6)
    business_hours_end = db.Column(db.Integer, default=18)
    business_hours_days = db.Column(db.String(100), default='Mon,Tue,Wed,Thu,Fri')
    # M12: the hours above are interpreted in this IANA timezone (UTC by default).
    business_timezone = db.Column(db.String(64), nullable=False,
                                  default='UTC', server_default='UTC')
    # M12: group-specific holidays supplement the organization-wide ones.
    holidays = db.relationship('Holiday', backref='group',
                               cascade='all, delete-orphan')
    # N1: items are owned by a workgroup so assignment decisions have an
    # obvious destination; deleting a group requires reassignment in the UI.
    inventory_items = db.relationship(
        'InventoryItem', back_populates='group', lazy='select')
    manager_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    ola_hours = db.Column(db.Float, default=2.0)
    users = db.relationship('User', secondary=user_groups, back_populates='groups', lazy='select')
    manager = db.relationship('User', foreign_keys=[manager_id], back_populates='managed_group', lazy='joined')

    def __repr__(self):
        return f'<Group {self.name}>'


class Holiday(db.Model):
    """M12: a full-day closure for SLA/OLA business-hour calculations.

    ``group_id IS NULL`` means the whole organization; a group-scoped holiday
    applies only to that group's OLA clock (in addition to global holidays).
    """
    __tablename__ = 'holiday'

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    label = db.Column(db.String(100), nullable=False, default='')
    group_id = db.Column(db.Integer, db.ForeignKey(
        'group.id', ondelete='SET NULL'), nullable=True, index=True)

    def __repr__(self):
        return f'<Holiday {self.date} {self.label}>'


class InventoryItem(db.Model):
    """N1: a lightweight inventory record owned by a workgroup.

    Names are globally unique so CSV imports and case selectors can resolve
    an item without ambiguity. Items are never hard-deleted by case edits;
    clearing a case's item simply NULLs the FK.
    """
    __tablename__ = 'inventory_item'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True, index=True)
    group_id = db.Column(db.Integer, db.ForeignKey(
        'group.id', ondelete='RESTRICT'), nullable=False, index=True)
    location = db.Column(db.String(120), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    hidden = db.Column(db.Boolean, nullable=False, default=False,
                       server_default='0')

    group = db.relationship('Group', foreign_keys=[group_id],
                            back_populates='inventory_items')

    def __repr__(self):
        return f'<InventoryItem {self.name}>'


class CaseState(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    sort_order = db.Column(db.Integer, default=0)
    hidden = db.Column(db.Boolean, default=False)
    # H4: moving a case into a state with this flag pauses its SLA clock.
    pauses_sla = db.Column(db.Boolean, default=False, nullable=False,
                           server_default='0')

    def __repr__(self):
        return f'<CaseState {self.name}>'


class CaseStateTransition(db.Model):
    """M10: configurable guard for a from -> to state change.

    NULL from/to means "any state". A disabled rule explicitly forbids the
    transition; with no rule at all the legacy behaviour (any visible state)
    remains so existing installs keep working.
    """
    __tablename__ = 'case_state_transition'

    id = db.Column(db.Integer, primary_key=True)
    from_state_id = db.Column(db.Integer, db.ForeignKey('case_state.id'),
                              nullable=True)
    to_state_id = db.Column(db.Integer, db.ForeignKey('case_state.id'),
                            nullable=True)
    # CSV of roles allowed to make this change: any, staff, admin,
    # assigned (case assignee), owner (submitter).
    allowed_roles = db.Column(db.String(100), nullable=False, default='any')
    requires_reason = db.Column(db.Boolean, nullable=False, default=True)
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    note = db.Column(db.String(200), nullable=True)

    from_state = db.relationship('CaseState', foreign_keys=[from_state_id])
    to_state = db.relationship('CaseState', foreign_keys=[to_state_id])


class CaseStateHistory(db.Model):
    """M10: structured, auditable timeline of state changes."""
    __tablename__ = 'case_state_history'

    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=False)
    from_state_id = db.Column(db.Integer, db.ForeignKey('case_state.id'),
                              nullable=True)
    to_state_id = db.Column(db.Integer, db.ForeignKey('case_state.id'),
                            nullable=True)
    # Names survive deletion/renaming of the state configuration.
    from_state_name = db.Column(db.String(100), nullable=True)
    to_state_name = db.Column(db.String(100), nullable=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    actor_name = db.Column(db.String(80), nullable=True)
    reason = db.Column(db.Text, nullable=True)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow,
                          nullable=False, index=True)

    case = db.relationship('Case', backref='state_history')
    actor = db.relationship('User')


class CaseType(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    sort_order = db.Column(db.Integer, default=0)
    hidden = db.Column(db.Boolean, default=False)
    sla_hours = db.Column(db.Float, default=0)

    def __repr__(self):
        return f'<CaseType {self.name}>'


class CaseCategory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    sort_order = db.Column(db.Integer, default=0)
    hidden = db.Column(db.Boolean, default=False)

    def __repr__(self):
        return f'<CaseCategory {self.name}>'


class RoutingRule(db.Model):
    """H6: configurable submission routing.

    Every criterion is optional; NULL matches any value. Among matching rules
    the lowest ``precedence`` wins, then the most specific rule (most criteria
    set), then the oldest rule id. A rule with no criteria acts as a catch-all
    fallback. Explicit CSV import values override routing.
    """

    __tablename__ = 'routing_rule'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    case_type = db.Column(db.String(100), nullable=True)
    category = db.Column(db.String(100), nullable=True)
    priority = db.Column(db.String(4), nullable=True)
    submitter_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=True)
    assignee_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    precedence = db.Column(db.Integer, nullable=False, default=100,
                           server_default='100')
    enabled = db.Column(db.Boolean, nullable=False, default=True,
                        server_default='1')
    strategy = db.Column(db.String(20), nullable=False, default='fixed',
                         server_default='fixed')
    last_assigned_id = db.Column(db.Integer, nullable=True)

    submitter = db.relationship('User', foreign_keys=[submitter_id])
    group = db.relationship('Group', foreign_keys=[group_id])
    assignee = db.relationship('User', foreign_keys=[assignee_id])

    def specificity(self):
        return sum(v is not None and v != '' for v in (
            self.case_type, self.category, self.priority, self.submitter_id))

    def __repr__(self):
        return f'<RoutingRule {self.name}>'


class Case(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    created_date = db.Column(db.DateTime, default=datetime.utcnow)
    resolved_date = db.Column(db.DateTime)
    # H7: resolved cases can be reopened with an audited reason.
    reopened_at = db.Column(db.DateTime, nullable=True)
    reopened_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    reopen_reason = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(50), default='open')
    case_type = db.Column(db.String(100))
    category = db.Column(db.String(100))
    state_id = db.Column(db.Integer, db.ForeignKey('case_state.id'), nullable=True)
    assignment_group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=True)
    assigned_to_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    submitted_for = db.Column(db.String(200), nullable=True)
    # L4: optional, validated recipient for on-behalf submissions. The free-text
    # ``submitted_for`` remains a display name; notifications use this address.
    submitted_for_email = db.Column(db.String(320), nullable=True)
    # Safe inbound reply token and optional service-tier SLA classification.
    reply_token = db.Column(db.String(64), nullable=True, unique=True,
                            index=True)
    service_tier = db.Column(db.String(50), nullable=True)
    sla_pause_reason = db.Column(db.Text, nullable=True)
    ola_started_at = db.Column(db.DateTime, nullable=True)
    ola_group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=True)
    sla_started_at = db.Column(db.DateTime, nullable=True)
    sla_paused_at = db.Column(db.DateTime, nullable=True)
    sla_total_paused_seconds = db.Column(db.Integer, default=0)
    ola_status = db.Column(db.String(20), nullable=True)
    sla_status = db.Column(db.String(20), nullable=True)
    # M1: target snapshots frozen when the timers start. Config edits must not
    # retroactively change historical countdowns/compliance. NULL means the
    # case predates snapshots; callers then fall back to live configuration.
    sla_target_hours_snapshot = db.Column(db.Float, nullable=True)
    ola_target_hours_snapshot = db.Column(db.Float, nullable=True)
    target_set_at = db.Column(db.DateTime, nullable=True)
    # F4: P1-P5 triage priority (P1 highest). NULL for cases created before this
    # field existed; new cases default to P3 (Medium) at submit time.
    priority = db.Column(db.String(4), nullable=True)
    # H6: routing rule that assigned this case's group/assignee at creation.
    routing_rule_id = db.Column(db.Integer, db.ForeignKey('routing_rule.id'),
                                nullable=True)
    # M2: link a recurrence/override to the case it resembles so staff can
    # review or merge duplicates instead of silently blocking submission.
    duplicate_of_id = db.Column(db.Integer, db.ForeignKey('case.id'),
                                nullable=True)
    # N1: optional inventory association; one item per case, while an item
    # may be referenced by many cases over time.
    inventory_item_id = db.Column(
        db.Integer, db.ForeignKey('inventory_item.id', ondelete='SET NULL'),
        nullable=True, index=True)

    # M2: indexed candidate narrowing for duplicate detection, plus a fast
    # lookup of overrides that need staff review/merge.
    __table_args__ = (
        db.Index('ix_case_status_created_date', 'status', 'created_date'),
        db.Index('ix_case_duplicate_of_id', 'duplicate_of_id'),
        # M24: composite indexes for the hot dashboard/all-cases filters.
        db.Index('ix_case_user_deleted', 'user_id', 'deleted_at'),
        db.Index('ix_case_group_deleted', 'assignment_group_id', 'deleted_at'),
        db.Index('ix_case_assignee_deleted', 'assigned_to_id', 'deleted_at'),
        db.Index('ix_case_deleted_created', 'deleted_at', 'created_date'),
        db.Index('ix_case_priority_created', 'priority', 'created_date'),
    )

    @property
    def customer_email(self):
        """L4: best customer recipient, with legacy free-text fallback."""
        if self.submitted_for_email:
            return self.submitted_for_email
        # Cases imported before this field existed often put an address in the
        # free-text name column; keep those notifications working.
        if (self.submitted_for and '@' in self.submitted_for
                and '.' in self.submitted_for.split('@')[-1]):
            return self.submitted_for
        return self.user.email if self.user else None

    # F4: triage priority levels, ordered highest -> lowest for sorting/labels.
    PRIORITY_LEVELS = ['P1', 'P2', 'P3', 'P4', 'P5']
    PRIORITY_LABELS = {
        'P1': 'Highest',
        'P2': 'High',
        'P3': 'Medium',
        'P4': 'Low',
        'P5': 'Lowest',
    }
    PRIORITY_DEFAULT = 'P3'

    @property
    def priority_label(self):
        return self.PRIORITY_LABELS.get(self.priority, '')

    # F4: Bootstrap severity mapped to each triage level for badge styling.
    PRIORITY_BADGE = {'P1': 'danger', 'P2': 'warning', 'P3': 'info', 'P4': 'secondary', 'P5': 'secondary'}

    @property
    def priority_badge_class(self):
        return self.PRIORITY_BADGE.get(self.priority, 'secondary')

    def priority_sort_key(self):
        """Lower index sorts first (P1 before P5); unknown/NULL sort last."""
        try:
            return (0, self.PRIORITY_LEVELS.index(self.priority))
        except (ValueError, TypeError):
            return (1, 0)

    # F5: soft-delete marker. Rows with a non-null deleted_at are hidden from
    # every normal query and purged from the DB once past the retention window.
    deleted_at = db.Column(db.DateTime, nullable=True)

    state = db.relationship('CaseState', foreign_keys=[state_id])
    routing_rule = db.relationship('RoutingRule', foreign_keys=[routing_rule_id])
    duplicate_of = db.relationship(
        'Case', remote_side=[id], foreign_keys=[duplicate_of_id],
        backref=db.backref('duplicates', lazy='select'))
    inventory_item = db.relationship(
        'InventoryItem', foreign_keys=[inventory_item_id])
    assignment_group = db.relationship('Group', foreign_keys=[assignment_group_id])
    assigned_to = db.relationship('User', foreign_keys=[assigned_to_id], back_populates='assigned_cases')
    user = db.relationship('User', back_populates='cases', foreign_keys=[user_id])
    reopened_by = db.relationship('User', foreign_keys=[reopened_by_id])
    comments = db.relationship('Comment', backref='case', lazy=True, cascade='all, delete-orphan')
    attachments = db.relationship('Attachment', backref='case', lazy=True, cascade='all, delete-orphan')
    ola_events = db.relationship('OLAEvent', backref='case', lazy=True, cascade='all, delete-orphan',
                                 order_by='OLAEvent.timestamp')
    sla_events = db.relationship('SLAEvent', backref='case', lazy=True, cascade='all, delete-orphan',
                                 order_by='SLAEvent.timestamp')
    tags = db.relationship('Tag', secondary=case_tags, back_populates='cases',
                           lazy='select')
    watchers = db.relationship('CaseWatcher', backref='case', lazy='select',
                               cascade='all, delete-orphan')
    clocks = db.relationship('CaseClock', backref='case', lazy='select',
                             cascade='all, delete-orphan')


class OLAEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=False)
    event_type = db.Column(db.String(50), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=True)
    group_name = db.Column(db.String(100))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    details = db.Column(db.Text, nullable=True)
    cycle_started_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.Index('uq_ola_event_threshold_cycle', 'case_id', 'event_type',
                 'cycle_started_at', unique=True),
    )


class SLAEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=False)
    event_type = db.Column(db.String(50), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    details = db.Column(db.Text, nullable=True)
    cycle_started_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.Index('uq_sla_event_threshold_cycle', 'case_id', 'event_type',
                 'cycle_started_at', unique=True),
    )


class Notification(db.Model):
    """F7: in-app notifications for staff.

    Created when a case is assigned to a user and when a case breaches its SLA/
    OLA target. Drives the nav unread badge and the /notifications center. The
    recipient_id foreign key is declared explicitly so the User relationship can
    use ``foreign_keys`` (User already owns other joins).
    """
    __tablename__ = 'notification'

    id = db.Column(db.Integer, primary_key=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=True, index=True)
    # M3: workflow events — assignments, breaches, comments, resolutions,
    # transfers, state changes, reopen and import assignments.
    event_type = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=True)
    is_read = db.Column(db.Boolean, default=False, nullable=False, index=True)
    read_at = db.Column(db.DateTime, nullable=True)
    archived_at = db.Column(db.DateTime, nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    recipient = db.relationship('User', back_populates='notifications', foreign_keys=[recipient_id])
    case = db.relationship('Case')

    @classmethod
    def unread_count(cls, user_id):
        return cls.query.filter_by(recipient_id=user_id, is_read=False,
                                   archived_at=None).count()


class KnowledgeArticle(db.Model):
    """F11: staff-authored knowledge base article used by chat retrieval (RAG).

    Articles may be created from scratch or promoted from a resolved case
    (``source_case_id``). Only ``is_published`` articles are visible to end users
    and are considered by the chat retrieval layer.
    """
    __tablename__ = 'knowledge_article'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=False)
    category = db.Column(db.String(100), nullable=True)
    tags = db.Column(db.String(300), nullable=True)
    is_published = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    source_case_id = db.Column(
        db.Integer, db.ForeignKey('case.id', ondelete='SET NULL'), nullable=True
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow,
                           onupdate=datetime.utcnow, nullable=False)

    author = db.relationship('User', foreign_keys=[created_by_id])
    source_case = db.relationship('Case', foreign_keys=[source_case_id])

    def __repr__(self):
        return f'<KnowledgeArticle {self.id} {self.title}>'


class ChatConversation(db.Model):
    """M15: server-side chat history scoped to one user and one role.

    The browser keeps only an optional short local draft; durable history lives
    here so a shared workstation cannot replay another account's RAG-grounded
    conversation.
    """
    __tablename__ = 'chat_conversation'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False,
                        index=True)
    role = db.Column(db.String(16), nullable=False, default='user')
    title = db.Column(db.String(200), nullable=False, default='Chat')
    messages = db.Column(db.Text, nullable=False, default='[]')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False,
                           index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow,
                           onupdate=datetime.utcnow, nullable=False)

    owner = db.relationship('User')

    def message_list(self):
        import json
        try:
            value = json.loads(self.messages or '[]')
            return value if isinstance(value, list) else []
        except (ValueError, TypeError):
            return []

    def set_messages(self, messages):
        import json
        self.messages = json.dumps(messages[-200:])

    def __repr__(self):
        return f'<ChatConversation {self.id} user={self.user_id}>'


class OrgSetting(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    business_hours_start = db.Column(db.Integer, default=6)
    business_hours_end = db.Column(db.Integer, default=18)
    business_hours_days = db.Column(db.String(100), default='Mon,Tue,Wed,Thu,Fri')
    # M12: business hours are evaluated in this IANA timezone.
    business_timezone = db.Column(db.String(64), nullable=False,
                                  default='UTC', server_default='UTC')
    smtp_server = db.Column(db.String(200), default='')
    smtp_port = db.Column(db.Integer, default=587)
    smtp_username = db.Column(db.String(200), default='')
    smtp_password = db.Column(db.String(200), default='')
    smtp_from_email = db.Column(db.String(200), default='')
    smtp_use_tls = db.Column(db.Boolean, default=True)
    # M7: days to keep audit rows before an export-before-purge. 0 disables it.
    audit_retention_days = db.Column(db.Integer, nullable=False, default=365,
                                     server_default='365')
    # M8: soft-deleted cases are hard-purged after this many days; 0 disables.
    case_retention_days = db.Column(db.Integer, nullable=False, default=365,
                                    server_default='365')

    @classmethod
    def get(cls):
        setting = cls.query.get(1)
        if not setting:
            setting = cls(id=1)
            db.session.add(setting)
            db.session.commit()
        return setting


class EmailLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=True)
    recipient = db.Column(db.String(200), nullable=False)
    subject = db.Column(db.String(300), nullable=False)
    body = db.Column(db.Text, nullable=False)
    sent_date = db.Column(db.DateTime, default=datetime.utcnow)
    direction = db.Column(db.String(20), default='outgoing')
    # H15: RFC Message-ID is recorded on outgoing mail so replies can be
    # threaded back to a case, and on inbound mail for idempotent processing.
    message_id = db.Column(db.String(255), nullable=True, unique=True,
                           index=True)
    sender = db.Column(db.String(320), nullable=True)
    # M18: 'sent', 'logged' (no SMTP configured), 'disabled', 'failed'.
    # H15 adds 'received' for inbound rows.
    status = db.Column(db.String(20), default='sent', index=True)
    error = db.Column(db.String(200), nullable=True)

    case = db.relationship('Case', backref='email_logs', lazy=True)


class EmailTemplate(db.Model):
    """M18: admin-editable named email subject/body templates."""
    __tablename__ = 'email_template'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False, unique=True, index=True)
    subject = db.Column(db.String(300), nullable=False)
    body = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow,
                           onupdate=datetime.utcnow, nullable=False)

    @classmethod
    def render(cls, name, default_subject='', default_body='', **context):
        from jinja2 import Template
        row = cls.query.filter_by(name=name).first()
        subject = row.subject if row else default_subject
        body = row.body if row else default_body
        return (Template(subject).render(**context),
                Template(body).render(**context))


class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    content = db.Column(db.Text, nullable=False)
    # M11: internal notes are visible only to staff and never emailed to the
    # submitter, used for KB drafting, or counted as a first customer response.
    is_internal = db.Column(db.Boolean, default=False, nullable=False)
    # M6: automated workflow comments must not count as a customer's first
    # response in reporting.
    is_system = db.Column(db.Boolean, default=False, nullable=False)
    created_date = db.Column(db.DateTime, default=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=False)

    user = db.relationship('User')


class Attachment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(200), nullable=False)
    filepath = db.Column(db.String(300), nullable=False)
    uploaded_date = db.Column(db.DateTime, default=datetime.utcnow)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=False)
    # L5: provenance/verification metadata and a soft-delete trail. Files are
    # unlinked physically only when they fall out of the retention window.
    content_type = db.Column(db.String(120), nullable=True)
    size_bytes = db.Column(db.Integer, nullable=True)
    checksum_sha256 = db.Column(db.String(64), nullable=True)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    deleted_at = db.Column(db.DateTime, nullable=True)
    replaces_attachment_id = db.Column(
        db.Integer, db.ForeignKey('attachment.id'), nullable=True)

    __table_args__ = (
        db.Index('ix_attachment_deleted_at', 'deleted_at'),
    )


class ApiToken(db.Model):
    """Bearer token for the automation API. Only the SHA-256 hash is stored."""
    __tablename__ = 'api_token'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    prefix = db.Column(db.String(12), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_used_at = db.Column(db.DateTime, nullable=True)
    revoked_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])


class Webhook(db.Model):
    """Outbound webhook endpoint for automation events."""
    __tablename__ = 'webhook'

    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String(500), nullable=False)
    secret = db.Column(db.String(200), nullable=False, default='')
    events = db.Column(db.String(500), nullable=False, default='*')
    enabled = db.Column(db.Boolean, nullable=False, default=True,
                        server_default='1')
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_called_at = db.Column(db.DateTime, nullable=True)
    last_status = db.Column(db.String(120), nullable=True)

    def listens_to(self, event):
        tokens = {e.strip() for e in (self.events or '').split(',') if e.strip()}
        return '*' in tokens or event in tokens


class InboundReview(db.Model):
    """Unmatched inbound mail held for staff review before case creation."""
    __tablename__ = 'inbound_review'

    id = db.Column(db.Integer, primary_key=True)
    message_id = db.Column(db.String(255), nullable=False, unique=True)
    sender = db.Column(db.String(320), nullable=True)
    subject = db.Column(db.String(300), nullable=False, default='')
    body = db.Column(db.Text, nullable=False, default='')
    status = db.Column(db.String(20), nullable=False, default='pending',
                       index=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class Tag(db.Model):
    __tablename__ = 'tag'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False, unique=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    cases = db.relationship('Case', secondary='case_tags',
                            back_populates='tags', lazy='select')


class SavedView(db.Model):
    """Saved case-list filter for one user or shared with all staff."""
    __tablename__ = 'saved_view'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    query_string = db.Column(db.Text, nullable=False, default='')
    is_shared = db.Column(db.Boolean, nullable=False, default=False,
                          server_default='0')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    owner = db.relationship('User', foreign_keys=[user_id])


class SlaPolicy(db.Model):
    """Extra SLA target rule by priority, service tier, customer or type."""
    __tablename__ = 'sla_policy'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    case_type = db.Column(db.String(100), nullable=True)
    priority = db.Column(db.String(4), nullable=True)
    service_tier = db.Column(db.String(50), nullable=True)
    customer_email = db.Column(db.String(320), nullable=True)
    hours = db.Column(db.Float, nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=True,
                        server_default='1')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    def matches(self, case):
        checks = []
        if self.case_type:
            checks.append((case.case_type or '').lower() == self.case_type.lower())
        if self.priority:
            checks.append((case.priority or '').upper() == self.priority.upper())
        if self.service_tier:
            checks.append((case.service_tier or '').lower() == self.service_tier.lower())
        if self.customer_email:
            checks.append((case.customer_email or '').lower() == self.customer_email.lower())
        return bool(checks) and all(checks)

    def specificity(self):
        return sum(bool(v) for v in (
            self.case_type, self.priority, self.service_tier, self.customer_email))


class EscalationRule(db.Model):
    """Extra breach recipient at a target percentage (for example 150%)."""
    __tablename__ = 'escalation_rule'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    threshold_pct = db.Column(db.Float, nullable=False, default=100.0)
    recipient_role = db.Column(db.String(20), nullable=False, default='group_manager')
    enabled = db.Column(db.Boolean, nullable=False, default=True,
                        server_default='1')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class CaseClock(db.Model):
    """Extra named business-hours clock attached to a case."""
    __tablename__ = 'case_clock'

    id = db.Column(db.Integer, primary_key=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    target_hours = db.Column(db.Float, nullable=True)
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    paused_at = db.Column(db.DateTime, nullable=True)
    paused_seconds = db.Column(db.Integer, nullable=False, default=0,
                               server_default='0')
    stopped_at = db.Column(db.DateTime, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)

    def elapsed_hours(self, now=None):
        from app.business_hours import org_business_hours_elapsed
        now = now or datetime.utcnow()
        end = self.stopped_at or now
        if self.stopped_at and self.paused_at and self.paused_at < self.stopped_at:
            paused_end = min(now, self.stopped_at)
            pause = org_business_hours_elapsed(self.paused_at, paused_end) * 3600.0
        elif self.paused_at and not self.stopped_at:
            pause = org_business_hours_elapsed(self.paused_at, now) * 3600.0
        else:
            pause = 0.0
        total = org_business_hours_elapsed(self.started_at, end)
        return max(0.0, total - (self.paused_seconds or 0) / 3600.0 - pause / 3600.0)


class CaseWatcher(db.Model):
    """Staff member who receives updates for a case without being assigned."""
    __tablename__ = 'case_watcher'

    case_id = db.Column(db.Integer, db.ForeignKey('case.id', ondelete='CASCADE'),
                        primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        primary_key=True)


class ScheduledReport(db.Model):
    """Scheduled CSV report delivered by email."""
    __tablename__ = 'scheduled_report'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    recipient = db.Column(db.String(320), nullable=False)
    filters = db.Column(db.Text, nullable=False, default='')
    frequency = db.Column(db.String(20), nullable=False, default='daily')
    enabled = db.Column(db.Boolean, nullable=False, default=True,
                        server_default='1')
    last_sent_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
