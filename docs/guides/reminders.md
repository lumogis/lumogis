# Reminders on your phone

A reminder rings on your phone at the time you chose, once or repeating. You set it on the **Reminders** page or with a sentence in chat. Reminders are your own: other members of the household can't see them.

## Before the first one

For a reminder to ring, your phone has to be set up once: see [Set up your phone](#set-up-your-phone). Until then, Lumogis says on the Reminders page and on the card in chat that reminders can't ring on your phone yet. You can set reminders before that; they are listed under **Due** when their time comes.

A reminder rings in your quiet hours too, because you chose the time.

## Set up your phone

A new Lumogis can't send notifications to phones yet. Whoever runs Lumogis switches that on once, for the whole household. After that, each person turns it on on their own phone.

### Once, on the computer that runs Lumogis

1. Turn on the secure address under **Settings → Home address** ([Secure address at home](../deployment/remote-access.md#secure-address-at-home)). Browsers allow notifications only at an `https://` address. Skip this if your household already opens Lumogis at one.
2. In a terminal, go to the folder that holds Lumogis's `docker-compose.yml`. While Lumogis is running, make a pair of keys:

   ```bash
   docker compose exec orchestrator python -c "from base64 import urlsafe_b64encode as b; from cryptography.hazmat.primitives.asymmetric import ec; n = ec.generate_private_key(ec.SECP256R1()).private_numbers(); p = n.public_numbers; k = lambda i, s=b'': b(s + b''.join(x.to_bytes(32, 'big') for x in i)).decode().rstrip('='); print('WEBPUSH_VAPID_PUBLIC_KEY=' + k([p.x, p.y], bytes([4]))); print('WEBPUSH_VAPID_PRIVATE_KEY=' + k([n.private_value]))"
   ```

   It prints two lines and changes nothing.
3. Open the file `.env` in the same folder. Add those two lines, and a third one with an email address of yours:

   ```bash
   WEBPUSH_VAPID_PUBLIC_KEY=<from the command>
   WEBPUSH_VAPID_PRIVATE_KEY=<from the command>
   WEBPUSH_VAPID_SUBJECT=mailto:you@example.com
   ```

   All three are needed. Use a real address: it goes to the push service of the phone's browser (Apple, Google or Mozilla) with each notification, as a contact, and some refuse a made-up one.
4. Run `docker compose up -d`. `docker compose restart` is not enough, because it keeps the old settings.

Do this once and keep the keys. With new keys, everybody has to turn notifications on again. Keep the private key to yourself.

### On each phone

1. Open Lumogis at its `https://` address and sign in.
2. **On an iPhone or iPad** (iOS 16.4 or newer), tap **Share**, then **Add to Home Screen**. Open Lumogis from the Home Screen and sign in there. In Safari itself, notifications are not available.
3. Go to **Settings → Notifications**. Under **On this device**, press **Enable browser push on this device** and allow notifications when the phone asks.

To try it, set a reminder two minutes ahead and lock the phone. If nothing arrives, check that all three lines are in `.env`.

If there is no button, the page says why: the keys are missing, the address is not `https://`, or notifications are blocked for Lumogis in the browser or phone settings.

### Or with the ntfy app

[ntfy](https://ntfy.sh) is a separate app for notifications. It needs neither the keys nor the secure address.

1. Whoever runs Lumogis adds `NOTIFIER_BACKEND=ntfy` to `.env` and runs `docker compose up -d`.
2. Install the ntfy app on your phone and subscribe to a topic with a long name that nobody can guess.
3. In Lumogis, open **Settings → Connected services**. On the card **Phone alerts (ntfy)** press **Connect**, enter the server (`https://ntfy.sh`, or your own) as **URL** and the same topic as **Topic**, and press **Save**.

Each person uses a topic of their own, because a topic rings every phone that subscribes to it.

Through ntfy a reminder only says "You have a reminder". Other notifications, such as one about an email, carry their own text, and whoever runs the server or knows the topic can read them: see [ntfy](../extending/extending-the-stack.md#ntfy--push-notifications), also for running your own server.

## Set one on the page

Open **Reminders** (on a phone it is under **More**), press **New reminder** and fill in what, the date, the time and how often: once, daily, weekdays, weekly, monthly or yearly. For daily, weekly, monthly and yearly you can also say every how many, from 1 to 52: every 2 days, every 3 months. For weekly you can choose the days.

Every few days, weeks, months or years is counted from the date you set. A ring that you snooze, or that is missed while Lumogis is off, does not move the later ones.

A reminder set for the 29th, 30th or 31st of each month rings on the last day of a month that is shorter.

## Set one in chat

Write it as you would say it, in English or German:

- "Remind me on Friday at 9 to call the plumber"
- "Remind me every second Tuesday at 6 pm to put the recycling out"
- "Remind me every other day at 8 to water the tomatoes"
- "Erinnere mich alle drei Monate am 1. an den Filter"
- "Erinnere mich morgen um halb acht an die Mülltonnen"
- "I need a reminder to call Sam on Friday"
- "Ich brauche am Freitag um 9 eine Erinnerung an den Müll"
- "Dentist on Friday at 10:40, please remind me"
- "Am Freitag um 9 an die Miete, bitte erinnern"
- "Show my reminders"

Lumogis answers with a card that shows the date and time it read. **Nothing is set until you press Set reminder.** Press **Change** to correct it first. When you name no time, Lumogis suggests one and says so. When a word about time is left in your text, a day looks mistyped, or two days or times don't agree, it asks you to check, and the card opens ready to change. It also asks you to check a plain "at 5" or "at 6", which it reads as the afternoon, and "at 6:45" without am or pm. In German a time with minutes ("um 6:45") is read on the 24 hour clock. It asks you to check, too, when your text says how something stands to a time ("the day before the party on Saturday", "before bed", "ab Montag"). A second day or time that it doesn't use stays in your text.

For every few months or years, name the day it starts from ("every 3 months on the 1st", "every 2 years on 12 May"). Without one, the first ring could be today or months from now, so Lumogis asks you to check. A day with no month ("every 2 years on the 5th") is checked too. It asks you to check, too, when a day of the week is named with every few days, or with months or years.

Lumogis reads these sentences itself, on your computer, without an AI model. It knows the usual ways of naming days, dates, times and repeats, not every way. In chat, write numbers above twelve in digits ("every 13 days"). Some things it can't do:

- remind you when something happens ("when I get home", "if it rains");
- look something up online and remind you of the answer (a date in one of your documents or notes is another matter: see [Do it for me in chat](do-it-for-me.md));
- repeat every few hours or minutes, every few nights, an unnamed number of times ("every few days") or more than every 52, on "the first Monday of the month" (also "every 3 months on the first Monday"), or "every weekday except Friday". It says so and shows no card. When you named a day or a time before those words, you get a card with them left in the text, to check.

When a message speaks of reminding but Lumogis doesn't read it as a reminder, it goes to the AI model, which is told that it can't set one; the model is told the same for your next two messages. To be sure a reminder is set, look for the card or open **Reminders**.

A message with a file attached is answered as a question about the file. If you have picked an online model that asks you to check the text before it is sent, reminder sentences go that way too: choose another model, or use the Reminders page.

The card is kept only while the page is open. After a reload the answer is still there, but the card is not.

## When it rings

The reminder moves to **Due** and stays there until you press **Done** or snooze it (10 minutes, 1 hour, or tomorrow at 9). **Pause** stops a reminder until you resume it. When the time of a one-time reminder has passed while it was paused, **Resume** asks for a new time, and **Save** resumes it.

When a repeating reminder's next regular time comes before the snooze ends, it rings at both times, and stays under **Coming up** until the snooze ends. **Done** ends both.

The notification through Lumogis Web shows your own words. A notification through ntfy only says "You have a reminder", and only goes to your own ntfy topic, not to a household one.

If Lumogis was switched off at the time, each missed reminder rings once when it is back and says when it was due. If there is no internet at the moment of the ring, that ring is lost and the reminder is under **Due**.

## Time zone

A reminder keeps the time of day in the zone it was set in, so 9:00 stays 9:00 when the clocks change. Your zone is under **Settings → Notifications**.
