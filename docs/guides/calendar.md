# Your calendar

Lumogis can read your calendar, so it knows what your day looks like. It only reads: it never adds, changes or deletes anything in your calendar. You add it under **Settings → Calendar**. Your calendars are your own, and each member of the household adds theirs.

## Add a calendar

Open **Settings → Calendar**, choose where your calendar is, fill in what it asks for and press **Check**. Lumogis shows the calendar's name and the next appointments of the coming 14 days. Give it a name and press **Add calendar**. Nothing is saved until a check has worked.

There are two ways in. With a **private link**, the calendar's service gives you a secret address to the whole calendar. With a **login**, you type a server address, a username and a password (the CalDAV way). The menus of these services change from time to time, so a step may be named a little differently.

### Google

A link. Google doesn't accept a username and password here.

1. On a computer, open Google Calendar and go to **Settings**.
2. Pick your calendar's name, then **Integrate calendar**.
3. Copy **Secret address in iCal format**.

### iCloud

A login. Your normal password doesn't work here.

1. Sign in at account.apple.com and make an app-specific password.
2. In Lumogis, type your Apple Account email and that password.

### Proton

A link.

1. In Proton Calendar on the web, open **Settings** and pick the calendar.
2. Under **Share with anyone**, make a link with full view and copy it.

### Outlook

A link.

1. On outlook.com, open **Settings**, **Calendar**, **Shared calendars**.
2. Publish a calendar with all details, then copy the ICS link.

### Another calendar, by link

Any private link that ends in `.ics` or begins with `webcal`.

### Another calendar, by login (CalDAV)

- Nextcloud: `https://your-address/remote.php/dav`, with your username and password (or an app password).
- Fastmail: `https://caldav.fastmail.com`, with an app password.

A login reads all the calendars of that account.

## Treat the link like a password

Whoever has a private link can read the calendar. Lumogis stores the link and the password encrypted and never shows them again. If a link got into the wrong hands, reset it in your calendar's service and give Lumogis the new one (see below).

Use an address that begins with `https`. With `http` on the internet, others on the way can read your calendar, and the check says so. On your home network `http` is fine.

## What Lumogis does with it

Lumogis looks every hour, and when you press **Sync now**. It keeps the appointments that are coming up in the next day (at most 100 at a time), with their time, place and description. An appointment you move or cancel is moved or removed at the next check; one that is over stays as it was. Appointments are summarised by the AI on your own computer, never by an online one.

An appointment that is in two of your calendars is kept once.

**Pause** stops the checks of one calendar until you resume it.

## Change a link or a password

Choose **Change link or login** in the calendar's menu (a calendar that can't be opened shows it as a button). Fill in the new link or login, press **Check**, then **Save**. The calendar keeps its name and its appointments, past ones and shared copies too. Don't remove it and add it again: removing forgets its past appointments and what you shared.

## A family calendar

There is no calendar for the whole household. Each member who wants the family calendar adds its link under their own Settings.

## When it stops working

The calendar's row under **Settings → Calendar** says what is wrong. Appointments already read stay. If another of your calendars has the same appointment, that one looks after it meanwhile.

- **Lumogis can't sign in:** choose **Change link or login** and type the current password. Nothing is lost.
- **The link doesn't work any more:** choose **Change link or login** and paste the new link. Nothing is lost.
- **Lumogis couldn't reach it:** it tries again at the next check.
- **The site now points to an address in your home network:** Lumogis no longer reads it. If the address is yours, choose **Change link or login** and paste the link again. Nothing is lost.

A very large calendar can be too large to read by link.

If you restore a household from a member's download, the calendar is there without its login. Choose **Change link or login** and type it again.

## Remove a calendar

Press **Remove** in the calendar's menu. Lumogis stops reading it and forgets its appointments, past ones too, and the copies shared with the household. A coming appointment that another of your calendars has too stays, with its shared copy. Your calendar itself doesn't change.

## For the person who runs the server

A calendar server on your home network, such as your own Nextcloud, works like any other. Lumogis notes when a link is saved whether its address was on your home network. A link to an address on the internet is never followed into your home network, also when its name points there later; the calendar then says so.

If you switched on the outbound ceiling (`LUMOGIS_FF_EGRESS_GUARD_CEILING=true`), it blocks calendar hosts, and Lumogis says it couldn't reach them. Add each host to `LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST` and restart.
