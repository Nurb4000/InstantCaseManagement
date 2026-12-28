# Admin Guide

This guide covers the basic operations for admins.
For normal case work, read the [Staff Guide](staff-guide.md).
For setup, configuration values, backups and deployment, read the main README.

## First checks

Before you change settings, make sure you can sign in as an admin.

Under **Admin → Organization Settings**, set:

- Organization business hours, working days and business time zone.
- SMTP server, port, username, password, sender address and TLS.
- Audit retention days and deleted-case retention days. Set `0` to disable a purge.

The features list on the public landing and login pages is hidden by default.
To show it, set `MARKETING_ENABLED=true` in `.env` and restart the app.

**Admin → Organization Settings** also has links to send a test email, view the
email outbox, manage email templates and test chat retrieval.
Use **Send a test email** to check mail delivery.
Keep a database and uploads backup before upgrades. See the README for the backup script.

After an upgrade, run the database migration:

```bash
flask --app run db upgrade
```

## Users and access

Open **Admin → Users**.

From this area you can:

- Create a user. Choose staff access and admin access as needed.
- Edit a user name or email address.
- Add or remove group memberships on the user detail page.
- Change staff or admin access.
- Reset a password. The user must change it at the next sign in.
  A reset also clears two-factor authentication and ends active sessions.
- Disable two-factor authentication when a user loses their device.
- Disable a user for offboarding.
- Reactivate a disabled user.

When you disable a user, choose an active staff member for open cases, or leave it blank to make them unassigned.
Disabling also removes group memberships, clears manager links and stops sign in and current sessions.
The action is written to the audit log.
After reactivation, add the group memberships again.
You cannot disable yourself or the last active admin.

## Groups, calendars and inventory

### Groups

Open **Admin → Groups**.

For each group you can set:

- Name, description and hidden state.
- Manager.
- Business hours, working days and time zone.
- OLA target hours.
- Members.

A hidden group is not offered for new selections.
A group with members cannot be deleted.
If cases, routing rules, OLA history or inventory items still use a group, choose another group before you delete it.
The app moves those records to the chosen group.

### Holidays and closures

Open **Admin → Holidays / Closures**.

Add a date with a label.
Choose **All groups** or one group.
A closure is not counted in SLA, OLA or report business time.

### Inventory

Open **Admin → Inventory**.

Add items with a unique name, owning workgroup, optional location or notes, and a hidden flag.
Staff can link one item to a case on submit or edit.
Hidden items stay on existing cases but are not offered for new links.
Deleting an item clears its case links.
When you delete a group, its inventory items move to the replacement group.

### States, transitions, types and categories

- **States:** set the name, order and **Pause SLA clock**.
  An admin-seeded pause state stops the SLA clock while a case is in that state.
  You can hide a state instead of deleting it.
- **State Transitions:** set a from state and to state, allowed roles, whether a reason is required, and enabled.
  The rule applies to single and bulk state changes.
  Blank values mean any state.
- **Types:** set the name, order and default SLA hours.
- **Categories:** set the name and order.

A state, type or category that is in use cannot be deleted. Hide it instead.

## Routing and assignment

### Routing rules

Open **Admin → Routing Rules** and click **New Rule**.

A rule can match case type, category, priority and submitter.
A blank criterion matches any value.
Choose a group and, if needed, an assignee.
Choose an **Assignment Strategy**:

- **Fixed assignee** uses the assignee you choose.
- **Least load** picks an active staff member in the target group with the fewest open cases.
- **Round robin** picks active staff in the target group in turn.

When a rule has no group, these two strategies pick from all active staff.

Rules run by precedence. The lowest number wins.
If two rules have the same precedence, the rule with more matching criteria wins.
If no rule matches, new cases go to the **Triage** group when it exists.
You can disable or delete a rule. A rule that cases still reference cannot be deleted.

### Workload

Open **Workload** from the top menu.
The page shows each active staff member's open case count and breached SLA or OLA count.
It also shows the number of unassigned cases in the groups you can see.
Click **View cases** to open that staff member's cases in **All Cases**.
Staff see only their own groups. Admins see all groups.

## SLA policies and escalation

### SLA policies

Open **Admin → SLA Policies**.

Add a policy with a name, hours and any matching values:

- Case type
- Priority
- Service tier
- Customer email

The first matching policy wins.
A policy gives the SLA target for a case.
The target is frozen on a case when its timer starts.
A later policy edit does not rewrite the target of a running case.

### Escalation rules

Open **Admin → Escalation Rules**.

Set a name, a threshold percentage and a recipient role:

- **Group manager**
- **Admins**
- **Assignee**
- **Group members**

When the SLA reaches the threshold, the chosen recipients get a notification and email.
If a group has no active manager, the group manager option goes to active admins.
Escalation rules add to the normal breach notice. They do not replace it.

## Reports and scheduled CSV

Staff can use **Reports** for trends, period comparison, metric definitions,
as-of dates and CSV export. See the [Staff Guide](staff-guide.md#reports).

To email a report on a schedule, open **Admin → Scheduled Reports**.
Set a name, recipient and frequency: daily, weekly or monthly.
The filters use query-string form. The scheduler currently applies `status` and `priority`, for example:

```text
status=open&priority=P1
```

The app emails the CSV as an attachment.
Click **Run now** to send it at once.
Scheduled reports need a working SMTP setup and a running scheduler process.
The scheduler checks due reports each hour.

## Email, inbound replies, webhooks and API

### Email

Open **Admin → Organization Settings** and use the email links on that page to:

- Send a test email.
- View the outbox and filter by delivery status or recipient.
- Resend a failed or selected message.
- Edit email templates and preview them.

Case emails and quick customer updates use the organization SMTP settings.
Quick updates are sent by staff from the case page.

### Inbound mail

Inbound mail is off by default.
To turn it on, set the IMAP values in the environment and start the inbound mail worker.
The README lists the variables and worker command.

Outgoing case email sets a `Reply-To` address with a per-case token: `reply+<token>@<domain>`.
The worker matches replies by that token, by a `[Case #N]` subject tag, or by `In-Reply-To`.
A matched reply becomes a case comment and its supported attachments are stored on the case.
Duplicate messages with the same Message-ID are dropped.

Open **Admin → Inbound Mail Review** when a message does not match a case.
- **Link to case** asks for a case ID and adds the message as an internal note.
- **Dismiss** marks the message as not needed.
You can view pending, linked, dismissed or all messages.

### Webhooks

Open **Admin → Webhooks**.

Add a URL that starts with `http://` or `https://`.
Enter the signing secret that your receiver will use and keep it safe.
Choose one or more events, or choose **all events**.

The events are:

```text
case.created
case.assigned
case.commented
case.state_changed
case.resolved
case.reopened
case.transferred
case.breached
```

Each call is a JSON POST with these headers:

- `X-Case-Event`: the event name.
- `X-Case-Signature: sha256=<hex>`: HMAC-SHA256 of the raw request body with your secret.

The list shows the last call time and result.
Use **Toggle** to pause or enable a webhook, or **Delete** to remove it.
The app sends each event once and does not retry a failed call.

### API tokens

Each user creates and revokes their own tokens under **API Tokens** in the user menu.
The token is shown once.
Clients send it as `Authorization: Bearer <token>` to `/api/v1`.
Access follows the user's normal group rules.
The API endpoints are listed in the README.

## Data, audit and maintenance

### Duplicates

Open **Admin → Duplicate Review** to see duplicate overrides and link or merge cases.
On a case page, staff can merge a linked duplicate with a reason.

### Import and export

Open **Admin → Import Cases** to upload a CSV.
Download the template first.
The preview shows skipped rows and can export an error report.
Choose how to handle duplicate rows, then commit the import.
All rows commit together.
Use the download icons on case lists to export CSV.

### Deleted cases and retention

Open **Admin → Deleted Cases** to restore a soft-deleted case.
You can preview cases eligible for purge and purge them after typed confirmation.
Set the automatic retention period in **Organization Settings**. `0` disables it.

### Audit and sign-in history

- **Audit Log** records admin and case actions. Filter by action, target, actor or date range, and export CSV.
- **Login History** shows sign-in attempts. Filter and export it in the same way.
- **Audit Retention** exports old audit rows to CSV before purge.

### Knowledge base and chat

Open **Knowledge Base** to create, edit, hide or delete articles.
Resolved cases can be turned into draft articles from the case page.
Chat answers use published articles. Staff chat can also use resolved cases.
Use **Test chat retrieval** on **Organization Settings** to check what the chat search finds.
`/chat/health` shows the chat backend settings and status.

### Backups and upgrades

Use the backup script in the README for the database and uploads together.
Run `flask --app run db upgrade` before you start a new version.
Do not run schema migrations from several web workers at the same time.
