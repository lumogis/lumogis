# The morning message

At 7 in the morning, in your own time zone, Lumogis sends you one message about your day: today's appointments, reminders, the email that needs you and what the house needs. Tap it to open the **Today** page (on a phone under **More**), which shows everything in full. The page also has **[New this week](what-lumogis-knows.md#new-this-week)**, which the message does not name. No AI model is used.

It reaches your phone once the phone is set up for notifications: [Set up your phone](reminders.md#set-up-your-phone). The **Today** page works without that.

## What is in it

- **Appointments** of today from your calendars ([Your calendar](calendar.md)). The message leaves out those that are over, and names timed ones before whole days.
- **Reminders** that are due or ring today ([Reminders](reminders.md)). A reminder that is due is named every morning until you press **Done**.
- **Email** that needs you, as a number only. The subjects and senders are on the page.
- **The house**, with Home Assistant connected ([Home Assistant and cameras](home-assistant.md)):
  - a leak, smoke, gas or carbon monoxide sensor that is on (only sensors that Home Assistant gives that type; a rain sensor is not a leak);
  - a door, window or lock that has been open or unlocked for 10 minutes or more;
  - bins today or tomorrow (see [below](#bins)); the message names at most four a day;
  - a battery that is low, or at 10 percent or less, except on phones;
  - a door, window, lock, leak, smoke, gas or carbon monoxide sensor, alarm or camera that has been offline for 10 minutes or more. TVs, light bulbs and phones are not counted.

A thing that is hidden in Home Assistant, or a camera Lumogis may not read, is left out. A cover without a type counts only when its name says garage, gate or Tor (also "Garagentor" and "Hoftor"). A Home Assistant group is left out of what is open when another opening is listed.

## When it stays silent

No message comes when there is no appointment still ahead today, no reminder, no waiting email and nothing **new** at home. An appointment that began before today, such as a week of holiday, is named but does not send a message by itself. A house fact is new when it began in the last 24 hours (and ten minutes). An older one, such as a window open for a week, does not send a message by itself; it is named when a message goes out for another reason, and it is on the page. A battery that only reports a percentage never sends a message by itself. After a restart of Home Assistant everything counts as new once.

Bins today or tomorrow are always a reason to send.

## What the notification shows

- When only email is waiting, you get the short message "3 emails need you today", which opens the Email page. In the browser it arrives only if you allowed notifications about email that needs you.
- The same permission is needed whenever email is the only reason for the message, for example email and a window that has been open for a week.
- Otherwise the notification through Lumogis Web names appointments, reminders and things in the house. It can be read on your lock screen. A long one ends with "More in Lumogis."
- A notification through ntfy never names any of them, because anyone who knows a topic's name can read it. It says how many emails need you, or "Your morning message is ready". The second only goes to your own ntfy topic, not to a household one. This is only so for the morning message and reminders: other notifications through ntfy, such as one about a single email, [carry their own text](../extending/extending-the-stack.md#ntfy--push-notifications).

Turn the message off under **Settings → Notifications**, in the line **Morning message**. Quiet hours that last past 7 hold it back.

## Bins

Lumogis reads bin days from the calendar of the **Waste Collection Schedule** integration, or of **Twente Milieu**, in Home Assistant. Other calendars are not read for this. If your Home Assistant has neither, the message has no bins.

## For the admin

`TRIAGE_BRIEF_HOUR` sets the hour (default 7) and `TRIAGE_BRIEF_ENABLED=false` turns the message off for the whole household. A member who never saved a time zone gets the server's (`TZ`), else UTC. Quiet hours go by the same zone.
