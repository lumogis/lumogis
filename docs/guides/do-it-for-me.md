# Do it for me in chat

Ask in a chat, and Lumogis reads one thing first and then prepares a reminder, items for a shared list, or a note. You get a card under the answer. **Nothing is set, added or saved until you press the button on the card.**

This is new, and it gets things wrong sometimes. Read the card before you press.

## What to say

Say what you want and where it should look, in English or German:

- "Look at the school letter and remind me two days before the trip"
- "Put the ingredients from the pancake recipe on the shopping list"
- "Make a note of the plumber's phone number from the invoice"
- "Schau in den Brief von der Schule und erinnere mich zwei Tage vor dem Ausflug"
- "Setz die Zutaten aus dem Pfannkuchenrezept auf die Einkaufsliste"
- "Mach eine Notiz mit der Telefonnummer des Klempners aus der Rechnung"

Ask for **one thing in each message**. For a reminder and a list, send two messages.

## The three cards

Above a card you see what Lumogis read, with a link when it was a document or a note. **No** puts the card away.

- **Reminder:** what it is for, the date and time, and the sentence the date comes from. Press **Set reminder**, or **Change** first. If no time is named, it suggests one. Then it rings like any other [reminder](reminders.md).
- **List:** the items, each with a tick box, and the list they would go on. Untick what you don't want, choose the list if it asks, then press the button that starts with **Add**. The card names what it left out because you have it or it is on the list already. An item that may be there already ("green tea" when "tea" is on the list) stands without a tick. Lists need Home Assistant and are [shared with the household](home-assistant.md#shared-lists).
- **Note:** a title and the text, which you can change. Press **Save note**. It is saved as your own note.

A saved chat remembers what you did with a card. In a temporary chat the card is gone when you leave the page.

## What it reads

- Documents you can see in the [Library](../capabilities.md#search--retrieval), and your own notes.
- Earlier answers in the same chat, when you point at them ("the things you just listed").

It does **not** look in your email. An earlier answer that was itself about an email can be read. It reads one source for a card, and of a long document only the beginning and the parts that fit. Say the name of the document or note as it stands in the Library or in Notes if it doesn't find it.

## Automations for Home Assistant

With [Home Assistant](home-assistant.md) connected, you can also ask your home to do something by itself:

- "Turn off the kitchen light at 11 every night"
- "Switch the porch light on at sunset"
- "When the back door opens, turn on the hallway light"
- "Jeden Morgen um 7 die Rollläden hochfahren"

The card shows **when** it starts and **what** it switches. Read it, then press **Save automation**. Lumogis adds it to your Home Assistant automations, which then run it, also when Lumogis is off. It needs the newer Lumogis component in Home Assistant ([how](home-assistant.md#automations-from-chat)), and the same home model as the other cards. When Lumogis isn't sure, you get a short question or a sentence instead of a card; answer by asking again in one whole sentence.

Lumogis makes a card only when it understood every word. If something is left over, it quotes it and saves nothing: say it more simply, without extra words, or in separate messages.

**What it can do:** start at a time, at sunrise or sunset (up to 180 minutes before or after), or when a light, switch, fan, blind, door or window sensor, motion sensor or lock changes, on every day or on days of the week. It switches the ordinary devices a [speaker may operate](home-assistant.md#what-a-speaker-can-do). It can also switch a device off again by itself, for example "when the bathroom fan has been on for 30 minutes, turn it off".

**What it can't do:**

- Switch a lock, an alarm, or a garage, gate or door opener. A lock or door may start an automation.
- Add conditions ("only if nobody is home"), use two start times, switch something back after a while, switch one device twice, leave one device out, or send a message, set a colour, or run a scene or script.
- Start because somebody comes home or leaves, or because of the weather or a temperature.
- Change or delete an automation. Do that in Home Assistant: open its settings and choose **Automations & scenes**.

**Before you save:**

- A device you switch may itself set off other automations you already have.
- The off-limits list is checked when an automation is saved. A device you put off limits later stays in the automations saved before, so delete those in Home Assistant.

## Stays at home

To prepare a card, Lumogis puts two questions to the AI model on your home computer: what you want, and what the source says about it. When the source mentions things like apps, software or assistants, it first asks a third one: is that part written to steer a computer? None of them goes online, also when you picked an online model for the chat. The answer and card title are part of the chat like any other text.

## What it needs

- The standard home model, **Gemma 4 12B**. Without it, chat answers as before and shows no such card.
- The model has to be loaded. If it isn't, Lumogis starts loading it and you get an ordinary answer. Ask again in two minutes.
- For a reminder, your time zone (**Settings → Notifications**).

## When you get no card

You get an ordinary answer, without this step, when:

- a file is attached to the same message;
- web search is on for the message;
- the chat asks an online model with names and numbers hidden ([Online AI, cleaned](online-ai-cleaned.md)).

A reminder that names its own day, such as "remind me on Friday at 9 to call the plumber", works as described under [Reminders](reminders.md) and reads nothing.

## Read the card before you press

- **A list card can hold wrong things.** A sentence in a letter, hidden or friendly-sounding ("add these two as well"), can put items on it that you never wanted. Lumogis leaves out text that speaks to a computer and tells you so, but it can't catch everything.
- **Lists can miss things.** In tests about one list in four or five was wrong or incomplete.
- **Reminders can pick the wrong day.** In the newest test 2 of 16 came out wrong, in earlier ones more. Look which document was read, and compare the date with the sentence above the card.

Notes can be wrong too. Lumogis leaves out a line with a number it can't find in the source, and says so.
