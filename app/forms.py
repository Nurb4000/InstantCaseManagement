import re
from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, TextAreaField, SelectField, BooleanField, SelectMultipleField, FloatField, HiddenField, IntegerField, DateField
from wtforms.validators import DataRequired, Email, Length, ValidationError, Optional, NumberRange

# Obvious/common passwords that must never be accepted, regardless of complexity.
WEAK_PASSWORDS = {
    'changeme', 'changeme123', 'password', 'passw0rd', 'admin', 'administrator',
    '123456', '12345678', '123456789', '1234567890', 'qwerty', 'abc123',
    'letmein', 'welcome', 'monkey', 'dragon', 'iloveyou', 'sunshine',
    'princess', 'football', 'baseball', 'master', 'shadow', 'trustno1',
}

MIN_PASSWORD_LENGTH = 6
USERNAME_PATTERN = re.compile(r'^[A-Za-z0-9_.-]+$')


def validate_username(form, field):
    """Keep usernames safe for URLs, mentions and inline display."""
    value = (field.data or '').strip()
    if not USERNAME_PATTERN.fullmatch(value):
        raise ValidationError(
            'Username may only use letters, numbers, dots, dashes and underscores.')


def validate_business_timezone(form, field):
    """M12: reject unknown IANA zones instead of silently using UTC."""
    name = (field.data or '').strip()
    if not name:
        return
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValidationError('Unknown timezone (use an IANA name such as Europe/London).')


def _check_password_strength(password):
    """Return a list of human-readable problems (empty list means the password is strong)."""
    problems = []
    pw = password or ''
    if len(pw) < MIN_PASSWORD_LENGTH:
        problems.append(
            f'Password must be at least {MIN_PASSWORD_LENGTH} characters long.')
    if not re.search(r'[a-z]', pw):
        problems.append('Password must contain a lowercase letter.')
    if not re.search(r'[A-Z]', pw):
        problems.append('Password must contain an uppercase letter.')
    if not re.search(r'[0-9]', pw):
        problems.append('Password must contain a number.')
    if not re.search(r'[^A-Za-z0-9]', pw):
        problems.append('Password must contain a special character.')
    if pw.lower() in WEAK_PASSWORDS:
        problems.append('This password is too common and cannot be used.')
    return problems


def password_is_strong(password):
    """Programmatic strength check (used by non-form code paths, e.g. admin bootstrap)."""
    return not _check_password_strength(password)


def password_complexity(form, field):
    problems = _check_password_strength(field.data)
    if problems:
        raise ValidationError(problems[0])


class LoginForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])
    # Optional progressive-CAPTCHA field; only rendered/validated when the S4
    # guard has surfaced a challenge for the request's IP.
    captcha = StringField('CAPTCHA', validators=[Optional()])


class ForgotPasswordForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])


class ResetPasswordForm(FlaskForm):
    new_password = PasswordField('New Password', validators=[
        DataRequired(), password_complexity])
    confirm_password = PasswordField('Confirm New Password',
                                     validators=[DataRequired()])

    def validate_confirm_password(form, field):
        if field.data != form.new_password.data:
            raise ValidationError('Passwords do not match.')


class RegisterForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(), Length(min=3, max=80), validate_username
    ])
    email = StringField('Email', validators=[
        DataRequired(), Email()
    ])
    password = PasswordField('Password', validators=[
        DataRequired(), password_complexity
    ])


class CaseForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=200)])
    description = TextAreaField('Description', validators=[DataRequired()])
    case_type = SelectField('Case Type', validators=[DataRequired()])
    category = SelectField('Category', validators=[DataRequired()])
    state_id = SelectField('State', coerce=int, validators=[Optional()])
    submitted_for = StringField('Submitted For', validators=[Optional(), Length(max=200)])
    # L4: validated address for on-behalf notifications (name stays separate).
    submitted_for_email = StringField(
        'Customer Email', validators=[Optional(), Email(), Length(max=320)])
    service_tier = StringField('Service Tier', validators=[Optional(), Length(max=50)])
    # F4: optional triage priority; defaulted to P3 in the submit route.
    priority = SelectField('Priority', coerce=str, validators=[Optional()], choices=[])
    # N1: one optional inventory item per case; choices are populated in the route.
    inventory_item_id = SelectField('Inventory Item', coerce=int,
                                    validators=[Optional()], choices=[(0, '— No inventory item —')])


class EditCaseForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=200)])
    description = TextAreaField('Description', validators=[DataRequired()])
    case_type = SelectField('Case Type', validators=[DataRequired()])
    category = SelectField('Category', validators=[DataRequired()])
    state_id = SelectField('State', coerce=int, validators=[Optional()])
    submitted_for = StringField('Submitted For', validators=[Optional(), Length(max=200)])
    submitted_for_email = StringField(
        'Customer Email', validators=[Optional(), Email(), Length(max=320)])
    service_tier = StringField('Service Tier', validators=[Optional(), Length(max=50)])
    state_change_reason = TextAreaField('Reason for State Change', validators=[Optional()])
    # F4: allow re-prioritising a case during editing.
    priority = SelectField('Priority', coerce=str, validators=[Optional()], choices=[])
    inventory_item_id = SelectField('Inventory Item', coerce=int,
                                    validators=[Optional()], choices=[(0, '— No inventory item —')])


class CommentForm(FlaskForm):
    content = TextAreaField('Content', validators=[DataRequired()])


class ChangePasswordForm(FlaskForm):
    current_password = PasswordField('Current Password', validators=[DataRequired()])
    new_password = PasswordField('New Password', validators=[DataRequired(), password_complexity])
    confirm_password = PasswordField('Confirm New Password', validators=[DataRequired()])

    def validate_confirm_password(form, field):
        if field.data != form.new_password.data:
            raise ValidationError('Passwords do not match.')


class LoginMfaForm(FlaskForm):
    # F10/H10: a 6-digit TOTP code or a 10-character backup code.
    code = StringField('Verification Code', validators=[DataRequired(), Length(min=6, max=32)])


class StateTransitionForm(FlaskForm):
    """M10: configure a guarded state transition."""
    from_state_id = SelectField('From State', coerce=int, choices=[(0, 'Any state')])
    to_state_id = SelectField('To State', coerce=int, choices=[(0, 'Any state')])
    allowed_roles = StringField(
        'Allowed Roles (comma-separated: any, staff, admin, assigned, owner)',
        validators=[DataRequired(), Length(max=100)], default='any')
    requires_reason = BooleanField('Require a reason', default=True)
    enabled = BooleanField('Allow this transition', default=True)
    note = StringField('Note', validators=[Optional(), Length(max=200)])

    def validate_allowed_roles(self, field):
        from app.state_transitions import ROLES
        roles = {r.strip() for r in (field.data or '').split(',') if r.strip()}
        if not roles:
            raise ValidationError('Select at least one role')
        unknown = roles - set(ROLES)
        if unknown:
            raise ValidationError(f'Unknown role(s): {", ".join(sorted(unknown))}')


class TwoFactorEnableForm(FlaskForm):
    # F10: confirm a freshly provisioned secret by entering its current code.
    code = StringField('Verification Code', validators=[DataRequired(), Length(min=6, max=6)])


class TwoFactorDisableForm(FlaskForm):
    # F10: prove ownership of the account before disabling the second factor.
    current_password = PasswordField('Current Password', validators=[DataRequired()])


class AssignForm(FlaskForm):
    assigned_to = SelectField('Assign To', coerce=int, validators=[DataRequired()])


class GroupForm(FlaskForm):
    name = StringField('Group Name', validators=[DataRequired(), Length(max=100)])
    description = TextAreaField('Description', validators=[Optional()])
    hidden = BooleanField('Hidden')
    business_hours_start = SelectField('Business Hours Start', coerce=int, choices=[(i, f'{i:02d}:00') for i in range(24)])
    business_hours_end = SelectField('Business Hours End', coerce=int, choices=[(i, f'{i:02d}:00') for i in range(24)])
    business_hours_days = SelectMultipleField('Business Days', coerce=str, choices=[
        ('Mon', 'Monday'), ('Tue', 'Tuesday'), ('Wed', 'Wednesday'),
        ('Thu', 'Thursday'), ('Fri', 'Friday'), ('Sat', 'Saturday'), ('Sun', 'Sunday')
    ])
    business_timezone = StringField(
        'Business Timezone (IANA, e.g. Europe/London)',
        validators=[Optional(), validate_business_timezone], default='UTC')
    manager_id = SelectField('Manager', coerce=int, validators=[Optional()])
    ola_hours = FloatField('OLA Target (hours)', validators=[Optional()], default=2.0)

    def validate_business_hours_end(form, field):
        if (form.business_hours_start.data is not None
                and field.data is not None
                and field.data <= form.business_hours_start.data):
            raise ValidationError(
                'Business hours end must be after business hours start.')


class HolidayForm(FlaskForm):
    """M12: full-day closure, global or scoped to one group (OLA only)."""
    date = DateField('Date (YYYY-MM-DD)', validators=[DataRequired()])
    label = StringField('Label', validators=[Optional(), Length(max=100)])
    group_id = SelectField('Applies to', coerce=int, choices=[(0, 'All groups')],
                           default=0)


class InventoryItemForm(FlaskForm):
    """N1: admin CRUD for a workgroup-owned inventory item."""
    name = StringField('Item Name', validators=[DataRequired(), Length(max=120)])
    group_id = SelectField('Workgroup', coerce=int, validators=[DataRequired()])
    location = StringField('Location', validators=[Optional(), Length(max=120)])
    notes = TextAreaField('Notes', validators=[Optional()])
    hidden = BooleanField('Hide from case forms')


class UserGroupForm(FlaskForm):
    user_id = SelectField('User', coerce=int, validators=[DataRequired()])


class AdminPasswordResetForm(FlaskForm):
    new_password = PasswordField('New Password', validators=[DataRequired(), password_complexity])
    confirm_password = PasswordField('Confirm New Password', validators=[DataRequired()])

    def validate_confirm_password(form, field):
        if field.data != form.new_password.data:
            raise ValidationError('Passwords do not match.')


class RoutingRuleForm(FlaskForm):
    """H6: match criteria (blank = wildcard) and routing target."""
    name = StringField('Rule Name', validators=[DataRequired(), Length(max=100)])
    case_type = StringField('Case Type', validators=[Optional(), Length(max=100)])
    category = StringField('Category', validators=[Optional(), Length(max=100)])
    priority = SelectField('Priority', choices=[('', 'Any')] +
                           [(p, p) for p in ('P1', 'P2', 'P3', 'P4', 'P5')])
    submitter_id = SelectField('Submitter', coerce=int, choices=[], validators=[Optional()])
    group_id = SelectField('Route to Group', coerce=int, choices=[], validators=[Optional()])
    assignee_id = SelectField('Assign To', coerce=int, choices=[], validators=[Optional()])
    strategy = SelectField('Assignment Strategy', choices=[
        ('fixed', 'Fixed assignee'),
        ('least_load', 'Least open cases'),
        ('round_robin', 'Round robin'),
    ], default='fixed')
    precedence = IntegerField('Precedence (lower wins)',
                              validators=[NumberRange(min=0, max=9999)],
                              default=100)
    enabled = BooleanField('Enabled', default=True)


class CaseStateForm(FlaskForm):
    name = StringField('State Name', validators=[DataRequired(), Length(max=100)])
    sort_order = SelectField('Sort Order', coerce=int, choices=[(i, str(i)) for i in range(1, 21)])
    pauses_sla = BooleanField('Pause SLA clock while in this state')


class CaseTypeForm(FlaskForm):
    name = StringField('Type Name', validators=[DataRequired(), Length(max=100)])
    sort_order = SelectField('Sort Order', coerce=int, choices=[(i, str(i)) for i in range(1, 21)])
    sla_hours = StringField('SLA Target (hours)', validators=[Optional()])


class CaseCategoryForm(FlaskForm):
    name = StringField('Category Name', validators=[DataRequired(), Length(max=100)])
    sort_order = SelectField('Sort Order', coerce=int, choices=[(i, str(i)) for i in range(1, 21)])


class KnowledgeArticleForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=200)])
    body = TextAreaField('Article Body', validators=[DataRequired()])
    category = StringField('Category', validators=[Optional(), Length(max=100)])
    tags = StringField('Tags', validators=[Optional(), Length(max=300)])
    is_published = BooleanField('Published')
    # F11: optional link back to the resolved case this article was drafted from.
    source_case_id = HiddenField(validators=[Optional()])


class AdminEditUserForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(), Length(min=3, max=80), validate_username])
    email = StringField('Email', validators=[DataRequired(), Email(), Length(max=120)])
    email_verified = BooleanField('Email address is verified')


class OrgSettingsForm(FlaskForm):
    business_hours_start = SelectField('Business Hours Start', coerce=int, choices=[(i, f'{i:02d}:00') for i in range(24)])
    business_hours_end = SelectField('Business Hours End', coerce=int, choices=[(i, f'{i:02d}:00') for i in range(24)])
    business_hours_days = SelectMultipleField('Business Days', coerce=str, choices=[
        ('Mon', 'Monday'), ('Tue', 'Tuesday'), ('Wed', 'Wednesday'),
        ('Thu', 'Thursday'), ('Fri', 'Friday'), ('Sat', 'Saturday'), ('Sun', 'Sunday')
    ])
    business_timezone = StringField(
        'Business Timezone (IANA, e.g. Europe/London)',
        validators=[Optional(), validate_business_timezone], default='UTC')
    smtp_server = StringField('SMTP Server', validators=[Optional()])
    smtp_port = StringField('SMTP Port', validators=[Optional()])
    smtp_username = StringField('SMTP Username', validators=[Optional()])
    smtp_password = PasswordField('SMTP Password', validators=[Optional()])
    smtp_from_email = StringField('From Email', validators=[Optional(), Email()])
    smtp_use_tls = BooleanField('Use TLS')
    # M7: 0 disables automatic audit-log purging.
    audit_retention_days = IntegerField(
        'Audit Log Retention (days; 0 disables)',
        validators=[Optional(), NumberRange(min=0)], default=365)
    case_retention_days = IntegerField(
        'Deleted Case Retention (days; 0 disables)',
        validators=[Optional(), NumberRange(min=0)], default=365)

    def validate_business_hours_end(form, field):
        if (form.business_hours_start.data is not None
                and field.data is not None
                and field.data <= form.business_hours_start.data):
            raise ValidationError(
                'Business hours end must be after business hours start.')


class AdminCreateUserForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(), Length(min=3, max=80), validate_username])
    email = StringField('Email', validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField('Password', validators=[DataRequired(), password_complexity])
    confirm_password = PasswordField('Confirm Password', validators=[DataRequired()])
    is_staff = BooleanField('Staff Access')
    is_admin = BooleanField('Admin Access')

    def validate_confirm_password(form, field):
        if field.data != form.password.data:
            raise ValidationError('Passwords do not match.')


class EmailTestForm(FlaskForm):
    recipient = StringField('Recipient', validators=[DataRequired(), Email()])
    subject = StringField('Subject', validators=[DataRequired(), Length(max=300)])
    body = TextAreaField('Body', validators=[DataRequired()])


class EmailTemplateForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired(), Length(max=80)])
    subject = StringField('Subject', validators=[DataRequired(), Length(max=300)])
    body = TextAreaField('Body', validators=[DataRequired()])
