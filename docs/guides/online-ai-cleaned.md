# Online AI with names and numbers hidden

Lumogis can ask an online AI for you and hide the names and numbers it finds first. You see the text before anything is sent, and only you can send it. When the answer comes back, Lumogis puts the real names in again, on this computer.

This is the privacy level **Online AI, cleaned** (**Settings → Privacy**). An admin has to [turn it on](#for-the-admin-turning-it-on).

- [Asking a question](#asking-a-question)
- [What is hidden](#what-is-hidden)
- [Models used through a subscription](#models-used-through-a-subscription)
- [What stays home](#what-stays-home)
- [What hiding can't do](#what-hiding-cant-do)
- [Seeing later what was sent](#seeing-later-what-was-sent)
- [For the admin: turning it on](#for-the-admin-turning-it-on)

## Asking a question

Ask as usual. Lumogis answers at home. If you want a second answer from an online AI, press **Ask online** under it, or pick an online model before you ask.

A panel opens, **Check before it goes online**. It shows the text that would be sent: your question, a few earlier messages of the chat, and up to about a page of passages from your documents that fit the question. Labels such as `[PERSON_1]` stand where names and numbers were.

- Tap a label to show the real word again, if the online AI needs it for a good answer. Showing one person's full name keeps other people with the same surname hidden.
- Tap any other word to hide it, or type it into **Hide another word**. A short word joined to another one, such as Oslo in OsloMarathon, stays, so read the text before you send.
- **Leave out** drops a passage or the earlier messages.
- **Send** sends exactly this text. **Cancel** sends nothing.

## What is hidden

Names of people, addresses, phone numbers, e-mail addresses, dates of birth, amounts of money, and the numbers of accounts, cards and ID documents, as far as Lumogis finds them. The names of your household and the people Lumogis knows about are looked for as well. When Lumogis is not sure, it hides the word.

In German, the "s" of "Annas Geburtstag" usually stays outside the label, so the panel shows `[PERSON_1]s`. Where the "s" may belong to the name, as in "Frau Peters", it is hidden with the name.

You can show a hidden word again, but not the number of an ID document, a bank account or a card.

### Names to hide

Lumogis already hides the names of members and of people it knows. Add others under **Settings → Privacy**, **Names to hide before a question goes online**, for example a child without an account. The list shows there when your privacy level is **Online AI, cleaned**. Write one person per line, the full name first and then nicknames after commas, such as `Annika Meier, Annika, Anni`, and press **Save**. The names of one line share one label. When more than one of them is in the same question, the longest one is put back in the answer. A name that is on two lines, such as `Oma` for two grandmothers, counts as a person of its own.

The list is for the whole household: every member can read and change it. Names only: a name that is also a word, such as Rose, hides that word too.

## Models used through a subscription

Some online models are used through a subscription, by way of the subscription's own program. That program adds text of its own to what Lumogis sends, which can include the account's email address. Lumogis can't show it, and says so under the text before you send and under **See what was sent**. The sentence only appears when the model's entry in the model file (`config/models.yaml`) has `subscription: true`.

## What stays home

- Pay slips, and bank, tax and ID papers.
- Photos and whole files. Only passages of text can be part of the question, and you see each one.
- Health questions, unless you turn on **Health questions may go online** for yourself in **Settings → Privacy**.
- Earlier answers in a chat, once any part of that chat had to stay home. This is so even for a short follow-up. Answers that came from online still go.
- Everything Lumogis does by itself, such as reading documents and suggesting follow-up questions.
- Edited messages, tapped suggestions and spoken questions when an online-only model is picked. Lumogis answers these at home.

If a question has to stay home, the panel says why and offers to answer it at home. When your privacy level is **Online AI allowed**, **Auto** keeps the rest of that chat at home too, after an answer from home; **Ask online** and picking an online model stay your choice.

## What hiding can't do

Hiding names is not the same as nobody knowing who asked.

- **The online service knows whose account asked.** It sees the key your household uses, and your home's internet address.
- **A story can point to a person without a name.** "The only dentist in our village" is still that dentist.
- **Some names are missed.** A nickname nobody entered in Lumogis (see [Names to hide](#names-to-hide)), an unusual name, or a name that is also an ordinary word can stay in the text.
- **Some papers are not recognised.** A pay slip that was scanned badly, or that has none of the usual words, can look like an ordinary letter.

So read the text before you send it. If in doubt, hide more or stay at home.

## Seeing later what was sent

The answer says **Online, 4 items hidden**. **See what was sent** under it shows the exact text again. It is kept with the chat and deleted with the chat.

**Settings → Privacy and data → What went online** counts these questions as online questions, and says how many went with names and numbers hidden. That number also includes questions in which you showed a word again, and questions with nothing in them to hide. An admin sees the two numbers for each member there, not the text. An admin can also download a member's data, which includes their chats.

## For the admin: turning it on

1. **Settings → Text cleaner:** turn it on. It needs a computer with 14 GB of memory, about 2.5 GB of downloads and about 6 GB of disk ([details](../deployment/quickstart.md#turn-on-the-text-cleaner)). It runs on this computer and has no internet access.
2. **Settings → AI models:** add the key of an online AI service, if there is none yet.
3. **Settings → Privacy:** choose **Online AI, cleaned**. From then on no question goes online unless the person asking has read and sent the text. Members can choose a stricter level for themselves.

While the text cleaner is off, no question can go online at this level.
