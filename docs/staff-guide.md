# Staff Guide

This guide covers the basic operations for staff.
An admin can also do these steps.
Some menus and cases depend on your group access.

## Sign in and account settings

1. Sign in with your username and password.
2. If two-factor authentication is on, enter the code from your authenticator app.
3. Open the user menu at the top right to change your account:
   - **Notification Preferences** controls which events notify you and by which channel.
   - **Appearance and Timezone** sets the theme and displayed time zone.
   - **API Tokens** creates tokens for scripts or tools.
   - **Two-Factor Authentication** sets up or changes your second sign-in step.
   - **Change Password** changes your password.

The theme options are dark, light and high contrast.
The display time zone changes the dates and times you see.
It does not change how the system calculates SLA or OLA time.
Leave the time zone empty to use the server time zone.

## Dashboard

The **Dashboard** shows your work in three lists:

- **Assigned Cases** are cases assigned to you.
- **Unassigned Cases in Your Groups** are open cases in your groups with no assignee.
- **Team Cases** are cases in your groups assigned to other staff.

Use the search box to search all fields or one field.
You can also set a **From** and **To** date.
Click **Clear** to remove the search and date filters.
Click the download icon to export a list as CSV.
The export uses the search and date filters shown.

Click a column heading to sort the table.
Drag the edge of a column heading to resize it.
Wide tables scroll from side to side.

## All Cases

Open **All Cases** from the sidebar.

Use the **Open** and **Resolved** buttons to switch lists.
The filter bar has field, search text, date range and tag controls.
Report links can also open **All Cases** with group, assignee, type, priority,
status or SLA bucket filters applied.

### Search comments and attachments

Set the search field to **All Fields** and enter your text.
This search also looks in comments and attachment file names.
Choose one field, such as **Title** or **Description**, to search only that field.

### Tags

Open a case and find the **Tags** box.
Enter one or more tags separated by commas.
Click **Save tags**.
You can enter up to 20 tags on one case.
Click a tag on the case to show all cases with that tag in **All Cases**.

### Saved views

A saved view stores the current search and filters.

1. Set the filters in **All Cases**.
2. Enter a name in **Save current view as...**.
3. Tick **Share with staff** if your team should see the view.
4. Click **Save view**.

Saved views appear at the top of **All Cases**.
Shared views show **(shared)** after the name.
Click a view name to use it.
Click **×** to delete a view you own.
An admin can delete any view.

### Bulk actions

1. Tick the cases in the list.
2. Choose an action in the **Bulk actions** box.
3. Fill in the needed value, such as a state, priority, assignee, group or reason.
4. Click **Apply**.

The actions are change state, change priority, assign, unassign, transfer group,
resolve, reopen, soft delete and export selected.
Enter a reason when the form asks for one.
Resolve needs a case assigned to you.
Reopen only changes resolved cases.

## Work a case

Open a case from a list or from a link in a notification.

### Assign and transfer

- **Take Ownership** assigns the case to you.
- **Assign** assigns the case to the staff member you choose.
- **Transfer** moves the case to another group.

### Resolve and reopen

When you own an open case, enter a resolution reason and click **Resolve Case**.
On a resolved case, enter a reason and click **Reopen Case** if the problem returns.

### Comments and attachments

Add a comment at the bottom of the case.

- A normal comment is public. The customer can receive it.
- Tick **Internal note** to keep the comment for staff only.
  The customer does not get an email for an internal note.
- Write `@username` to notify a staff member.
  The mentioned staff member gets a notification.
  Use the exact username.

Use the attachment control to add a file.
You can download or remove attachments from the case when your role allows it.

### Watch a case

Click **Watch case** to follow a case without being its assignee.
When someone comments, you get a notification.
Click **Stop watching** to stop these notifications.

### Quick customer update

On an open case, use these buttons to send a short update to the customer:

- **Ask for more information**
- **Still working on it**

The app adds a public system comment and sends an email to the customer.
These buttons are hidden on resolved cases.
The case needs a customer email address, or the submitter needs an email address.

### Extra clocks

Some cases need a second timer, such as a wait for a vendor.

1. Enter a clock name and, if you want, a target in hours.
2. Click **Add clock**.
3. Use **Pause**, **Resume** or **Stop** as the work changes.

Extra clocks count business hours.
A stopped clock cannot start again.

### Duplicate cases

If the app finds a possible duplicate, the case page shows a link to the other case.
If the two cases are the same problem, enter a reason and click **Merge**.
The merge moves the comments, attachments and events to the remaining case.

## Reports

Open **Reports** from the sidebar or top menu.

Set the date range and choose **Daily**, **Weekly** or **Monthly**.
You can also filter by group, assignee, type, priority, status and SLA state.

- **As of** shows cases created on or before the end of that date.
- **Include deleted** adds soft-deleted cases to the report.
- **Compare previous period** compares the main numbers with the period before your date range.

The **Trends** table shows created and resolved cases for each period.
Breakdown rows link to the matching cases in **All Cases**.
The **Metric definitions** at the bottom explain each number.
Click **Export CSV** to download the report with its active filters.

SLA compliance uses resolved cases that have an SLA target.
First response excludes system comments and internal notes.
Resolution time uses business hours and holidays.

## Notifications, knowledge and chat

- The bell icon shows recent notifications. Click **View all notifications** for all of them.
  You can filter notifications and mark them read or archived.
- **Knowledge** opens the knowledge base. Browse or search the published articles.
- **Chat** opens the assistant. It answers from published articles.
  Staff chat can also use resolved cases as sources.

## API tokens

Use an API token when a script or tool must call the case API.

1. Open **API Tokens** in the user menu.
2. Enter a name, such as `Monitoring`.
3. Click **Create token**.
4. Copy the new token now. The app shows it only once.
5. Send it as `Authorization: Bearer <token>` to `/api/v1`.

Tokens follow your normal group access rules.
Treat a token like a password.
Click **Revoke** when you no longer need it.
The endpoint list is in the main README.
