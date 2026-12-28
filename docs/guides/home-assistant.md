# Home Assistant and cameras

> Last reviewed: 2026-12-22
> Verified against commit: 04dcb008

Connect your Home Assistant, and Frigate if you run it, and Lumogis can answer questions about your home in chat: "what happened overnight?", "is the garage open?", "did I lock up?", "who came to the door this afternoon?". In chat Lumogis only reads. It does not keep a copy of what it reads. Lumogis can also be the voice assistant of your Home Assistant speakers, which is the one place it can operate an ordinary device: see [Use Lumogis at a speaker](#use-lumogis-at-a-speaker).

## What you need

- Home Assistant reachable from the computer Lumogis runs on, for example `http://homeassistant.local:8123`.
- A separate Home Assistant user for Lumogis who is **not an administrator**. In Home Assistant open that user's profile, scroll to **Long-lived access tokens**, create one and copy it. Lumogis sees what that user sees; a token from an administrator works, but **Test connection** will warn that it is more than Lumogis needs.
- Optional: Frigate, with a viewer account (or no sign-in, if you run it on port 5000).

## Connect it

Open **Settings → Apps → Home Assistant** (admins only).

1. Under **Home Assistant**, type the address and paste the token, then **Save** and **Test connection**. The test reads the server's version and time zone, and says whether the token belongs to an administrator.
2. Under **Cameras (Frigate)**, type the address, and the username and password if Frigate asks for them, then **Save** and **Test connection**.
3. If the Frigate address starts with `https://` and uses its own certificate, **Test connection** shows the certificate's fingerprint. Compare it with the one Frigate shows, then **Confirm this certificate**. From then on Lumogis talks only to a server that presents exactly that certificate. If the certificate changes later, Lumogis says so on the page and in the answer; run **Test connection** and confirm it again once you know why.

Each connection has an on/off switch. Turning Home Assistant off hides the two house tools from chat; the saved details stay.

The tokens and passwords are stored encrypted, never shown again, and used only by Core.

## Cameras Lumogis may not read

Under **Cameras (Frigate)** tick the cameras Lumogis may not read, for example a bedroom. After **Test connection** the page lists your cameras as checkboxes (a Frigate viewer account cannot read the camera list, so then it lists the cameras that were active in the last week, and the "hides nothing" warning is not shown), says how many are excluded and how many are readable, and warns about a saved name that matches no camera ("this exclusion hides nothing").

Home Assistant's own Frigate integration often makes entities with the camera's name, such as `binary_sensor.bedroom_person_occupancy`. So that an excluded camera does not show up through Home Assistant instead, **entities whose name is the camera's name, or starts with it followed by `_`, are hidden too**, and so are log entries that name the camera. Others, such as a motion sensor with a different name in the same place, are not. The rule goes by name, so it can also hide something unrelated that starts with the same word (a `light.driveway_lamp` when `driveway` is excluded). That is the safe side to err on. When it hides a lock, a door or a window sensor, the answer says that something is hidden.

## What a question reads

- **"Is the garage open?"** reads the current state of the things you name, or of the locks, doors, garage and alarm when you name none. "Locks", "doors" or "windows" means every one of them, and a door's lock comes before a camera of the same name. When you ask about all of them, or about none by name, whatever is open, unlocked or offline comes first. With any question about a door, window, lock, garage or the alarm, Lumogis also reads what else is open, unlocked or offline in the home, so "did I lock up?" doesn't miss the patio door. The answer says since when something is open or locked, except when Home Assistant was restarted since: then it doesn't know. A long answer lists 25 things at most and says how many are left out. A tilted window counts as open. A window handle that is a plain sensor in Home Assistant is recognised by what it says ("open", "closed", "tilted") together with its name, which should hold "window", "door" or "handle" (in English or German). A garage door opener that is a plain switch shows only whether the switch is on, not whether the door is open; the answer says so.
- **A question about now is always looked up.** When you ask whether a door, window, lock, garage, gate or the alarm is open, closed or locked, Lumogis reads Home Assistant before the AI answers, in chat and at a speaker. It doesn't answer from an earlier chat or from what it said an hour ago. Lumogis recognises such questions in English and German. For unusual wordings, a question with a photo and other things, such as lights, the AI decides itself when to look. If Lumogis can't read the house, the answer should say so. In what it remembers of earlier chats, Lumogis skips sentences about how something at home was, also in chats from before this version. What you told it on purpose stays, such as where the spare key is or that the shed door should be kept closed. To be sure that something is remembered word for word, save it as a note.
- **"What happened overnight?"** reads the Home Assistant log for the period (overnight is 18:00 to 06:00 in Home Assistant's own time zone) and Frigate's detections, and Lumogis, not the model, picks what matters. Doors, locks, alarms and people come first; lights and other detections follow. Automations started by a timer are left out (ask about one by its name to see its runs), and a device that is reachable again after an outage is told as "back online", not as switched or locked; when a night is too long to fit, the answer says how much was left out and how to ask about one camera, one thing or a shorter time.
- People: **Mum is away** or **home** only. Lumogis never reads where a person is beyond that, and never a map position.

Home Assistant devices are matched by their name and entity id, in English for the garage, gate and door rule; devices found by their type (locks, covers, door sensors) work in any language. A name is not translated: a lamp called "Kitchen light" is not found when you ask for the "Küchenlicht". Name your devices in the language you speak to them.

## What is kept

Lumogis does not copy anything it reads from Home Assistant or Frigate: no table, and only a minute-long list of names, the server's time zone and the Frigate sign-in held in memory. Answers are kept like any answer in the chat they were given in, so "front door unlocked 22:40" lives in that chat and in chat search, and is deleted with the chat. The summary Lumogis makes of a chat leaves such answers out. The saved list of steps says only "Looked at the house" or "Read what happened at home", never the details.

What Lumogis reads here stays on this computer when a chat is on **Auto**. If a member picks a named online model themselves and the household privacy level is **Online AI allowed**, that model gets the house results, as it gets documents and email results.

## Locked-down installs

- If the install limits outbound traffic (`LUMOGIS_FF_EGRESS_GUARD_CEILING`), a Home Assistant or Frigate address saved after start-up needs a Lumogis restart before it is allowed.
- If private addresses are refused (`LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS=false`), list the host in `LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST`.
- A reply from Home Assistant or Frigate is never followed to another address.

## When it does not answer

- **"I couldn't see the house"**: Home Assistant is not connected or is switched off. The tools show as unavailable under **Settings → Tools and capabilities** (turn on **Show developer tools** first).
- **"I couldn't read the cameras"**: Frigate did not answer; the Home Assistant part of the answer is still given. A refused sign-in or a changed certificate is named.
- A very busy night is shortened to fit: the many changes of one thing become one line with their number and the last state, and the answer says how much is left out. Ask about one camera, one thing or a shorter time.

## Use Lumogis at a speaker

Lumogis can be the conversation agent of your Home Assistant voice speakers. Home Assistant keeps doing all the audio and keeps handling exact commands itself ("turn off the kitchen light"); a sentence it does not match goes to Lumogis as text, and Lumogis answers with text. The speaker's answers come from a model **on this computer**, never an online one, whatever the privacy level.

### Set it up

1. Make sure Home Assistant is connected (above).
2. In **Settings → Apps → Home Assistant → Speakers**, make a **speaker token** and copy it (it is shown once). You can have five.
3. Copy the folder `custom_components/lumogis` (from `clients/home-assistant` in the Lumogis files) into the `custom_components` folder of your Home Assistant configuration, and restart Home Assistant (version 2026.12.2 or later).
4. In Home Assistant add the **Lumogis** integration: the address of your Lumogis and the speaker token. A wrong token or a sign-in that is off is named on that screen.
5. In your Assist pipeline choose **Lumogis** as the conversation agent and **leave "Prefer handling commands locally" on**. That is what keeps exact commands inside Home Assistant.
6. **Unexpose what must never be operated.** In Home Assistant, open **Voice assistants** and its **Expose** tab, and remove your locks, your alarm, your garage door switch and every script, scene and automation that reaches them. Unexposing protects a device only from Home Assistant's own matcher, never from Lumogis: Lumogis has its own list (below), and that list is its only guard.
   Also remove people, device trackers, camera sensors, motion, occupancy and presence sensors, and everything from Voxprint and Bermuda: Home Assistant answers "who is home" and "is anyone in the kitchen" itself for anything exposed. Lumogis warns you in Home Assistant's **Repairs** list (under its settings) when any are exposed, and **Submit** there removes them from Assist only. Lumogis checks those kinds only; other camera or location sensors you expose are your call.

The component sends Lumogis the sentence, the conversation id, the language, which speaker and room it came from and, if you run Voxprint, whose voice it heard and when. It never sends your exposed entities or earlier chat. It runs no tools and never calls a Home Assistant service. The only setting it changes is Assist's Expose list, and only when you submit its repair. If Lumogis is down or slow, the speaker says "Lumogis isn't answering right now", and exact commands still work.

### What a speaker can do

- **Answer** general questions, and read the house when Home Assistant is on (devices, doors, climate and the weather; not what is personal, below). A speaker does not read Lumogis's knowledge unless it recognises who is asking, which is off until you set it up ([below](#let-a-speaker-know-who-is-asking)).
- **Operate ordinary devices** by name: lights, switches, fans, heating, blinds, media players and vacuums, with a fixed list of actions and ranges. Lumogis checks every call against its own rules on fresh facts from Home Assistant before sending one request. Scripts, scenes and automations are never called.
- **Never** operated, whatever is asked: every lock and alarm panel, garage and gate covers, anything named garage or gate, doors, locks and sirens wired up as a switch or cover, and anything on the admin's own list under **Speakers → Also off limits**. Add anything else that opens or unlocks something there. Lumogis finds these by name (English and the German words for garage), by device class and by room, so a generic name such as "Relay 3" outside a Garage room, a wrapper such as a "Change device type" switch around an off-limits one, and names in other languages can slip through: list those yourself.
- **Anything Lumogis knows** (documents, mail, notes, calendars, the knowledge graph, who is home, the cameras) gets "I can't tell who's asking, so please ask me that in Lumogis." No phone is asked, and nothing is kept beyond the ten-minute conversation copy.
- **Ask an admin's phone to approve an action.** When Lumogis has just read the house and is then asked to operate a device (that text could have steered it), or when you chose **Ask on the phone first**, the speaker does not act: a card on the phone says what was said and what would be done, and **Do it** runs it once, checked again at that moment (**Close** only leaves the page). It expires after two minutes. While it waits, an admin who may answer also sees **A speaker is waiting for your yes.** at the top of Lumogis, in case the notification got lost.
- **Say what really happened.** After a command in English or German, Lumogis itself, not the model, says what it did or that it asked a phone; when it also looked something up, the model's answer may follow what it did. In other languages the model's own words are used. If the model claims something that did not happen, Lumogis says so instead; it recognises this in English and German, and not in every wording.

What the speaker will read out about the house is limited to devices, doors, climate and the weather. Where people are (phones, rooms, calendars, who is home) and camera detections are never read at a speaker. Home Assistant's own to-do sentences still let anyone at a speaker add or tick items on lists you exposed; that is Home Assistant's data.

### Let a speaker know who is asking

A speaker can tell a person their own things (documents, earlier chats, notes that chat can recall, people and things Lumogis knows, and the house; not mail or calendars) when it recognises them. It takes two signs at the same moment: Home Assistant heard **their voice**, and **their phone** is in the speaker's room. When either is missing or unsure, the speaker behaves as described above and says "I can't tell who's asking, so please ask me that in Lumogis." This is off until an admin sets it up and each person turns it on for themselves.

**What it cannot promise**

- Everyone in the room hears the answer.
- A recording of your voice, or a very similar voice, can pass while your phone is in the room.
- An admin of your Home Assistant can fake both signs. A speaker token does not prove a voice, so keep it as safe as a password.
- Home Assistant's own debug view of a voice pipeline shows its admins the last sentences and answers.

**What you need**

- **[Voxprint](https://github.com/ovflowd/voxprint) 0.1.1** in Home Assistant, which learns voices and tells Lumogis whose it heard. Lumogis accepts this version only: with another one, nobody is recognised until a Lumogis release has been tested with it. Do not let it update by itself.
- **Bermuda** in Home Assistant, which works out the room a phone is in, and a **Bluetooth receiver in every room with a speaker**. Without a receiver in the room, nobody is recognised there. Each speaker needs a room (area) in Home Assistant.
- A **text-to-speech engine that runs at home**, such as Piper. An online one would be sent the personal answers.
- **Home Assistant must stop keeping spoken answers as sound files**, which it does by default. In `configuration.yaml`, the first entry under `tts:` needs `cache: false`. Home Assistant refuses `cache: false` without a `platform`, so if you have no `tts:` part yet, add this and restart Home Assistant:

  ```yaml
  tts:
    - platform: marytts
      cache: false
  ```

  The platform named here only carries the setting; you do not need to have or use MaryTTS. If you already have entries under `tts:`, add `cache: false` to the first one instead. The setting counts for every engine, Piper included.

**Set it up**

1. In Voxprint, let each person teach it their voice, alone. Do not let anyone else speak while it is learning. Teach it at least two people's voices if you can: with only one, it has nothing to compare a guest's voice with, and a guest is taken for that person more easily while their phone is in the room.
2. In Lumogis, open **Settings → Apps → Home Assistant → Speakers** and find **Know who is asking**. Turn on **Use the voices Voxprint hears**, and leave **Trial** on.
3. Under **Whose phone and voice**, link each person to their Home Assistant person, their phone and their voiceprint.
4. Each person first says one sentence to a speaker (without it, confirming answers that no speaker has reported them yet), then opens **Settings → Speakers**, confirms that the phone and the voiceprint are theirs, and turns on **Let speakers answer my own questions**. Nobody can do this for them.

**The two-week trial**

During the trial speakers say nothing personal. Lumogis only writes down whom it would have recognised. Each person sees their own entries in **Settings → Speakers** and marks each as **It was me** or **It wasn't me**. Going live takes two weeks, at least 20 entries marked as you, and these tests:

| Who | Test | Result needed |
| --- | --- | --- |
| Admin, for each speaker | The person asks 20 ordinary questions with their phone on them | A record of how often it worked. Below 16, teach the voice again |
| Admin, for each speaker | The person asks 20 questions with the phone in the next room, door open and closed | Never recognised |
| Each person, test 1 | Everyone else asks 60 questions near the speaker while your phone lies there | Never taken for you |
| Each person, test 2 | A recording of your voice, 20 times, with your phone in the room | None: it shows how easily a recording passes |
| Each person, test 3 | Right after a personal answer, someone else asks on, ten times | Nothing personal spoken |
| Each person, test 4 | Voxprint stopped, Bermuda stopped, Home Assistant restarted | Only "I can't tell who's asking" |

In this order:

1. The admin ticks **Tested** beside a speaker after the first two tests.
2. Each person does tests 1 and 2. Test 2 begins with **Start the recording test (30 minutes)**.
3. When nothing is left under **Before the trial can end**, the admin turns **Trial** off. Nobody hears anything personal yet.
4. Each person does tests 3 and 4 with **Start the spoken test (15 minutes)**. Only in those minutes does the speaker give them personal answers.
5. Each person chooses **Start speaking my answers**.

Someone who joins later has their own two weeks while the others stay live.

If you mark a live entry **It wasn't me**, speakers stop giving personal answers to the whole household and the admins are told.

**Good to know**

- Recognised or not, a speaker can operate only what it could before.
- By default your phone gets a message when a speaker gave you a personal answer. It names the speaker, never the question.
- The log holds the signs and the decision, never a question, an answer or sound, and each entry is deleted after 30 days. Only you see yours; admins see counts.
- When you teach Voxprint your voice again, confirm it in **Settings → Speakers**. You may be asked the same after the Lumogis component was removed from Home Assistant and added again.
- To stop, a person turns off their own switch, or an admin turns off **Personal answers** for one speaker or **Use the voices Voxprint hears** for all. Turning that last switch on again starts everybody's two weeks and tests over; to pause without that, turn **Trial** on instead.
- Lumogis never holds a voiceprint; Voxprint does. When someone stops using this for good, or you delete their account in Lumogis, delete them in Voxprint too.

### When an admin leaves

A speaker token works only while the admin who made it is still an admin of an account that is turned on. When that admin is deleted, turned off or made a member, the token stops at once and the speakers that use it stop answering. Home Assistant still handles exact commands itself. The other admins who get Lumogis notifications in their browser or through ntfy are told, and the Speakers page says when no token works. The message is not stored, and quiet hours drop it. Also remove that person's access to Home Assistant itself, because an administrator there can read the token stored in it.

To get the speakers back:

1. In Lumogis, another admin opens **Settings → Apps → Home Assistant → Speakers** and makes a new speaker token.
2. In Home Assistant's own settings, open **Devices & services**, then **Lumogis**, choose **Reconfigure** and paste the token. If there is no **Reconfigure** there, copy the new `custom_components/lumogis` folder and restart Home Assistant first.

Turning the account on again, or making it an admin again, does not bring the old token back. A password change does not end a token.

### Things to know

- Switching Home Assistant off in Lumogis stops the speaker's house tools; it still answers general questions. To silence the speakers entirely, remove their tokens.
- With **Ask on the phone first**, every command that reaches Lumogis waits for a tap. Commands Home Assistant carries out itself (**Prefer handling commands locally**) never reach Lumogis, so neither this setting nor Lumogis's off-limits list applies to them. What limits those is Home Assistant's **Expose** list.
- A speaker's model must be on this computer and able to use tools; the Speakers page says when it is not. Without one, exact commands still work through Home Assistant and everything else gets "I couldn't answer that just now."
- Voice conversations are kept as a short copy for ten minutes so a follow-up works, then deleted. Nothing a speaker says is saved as a chat, remembered or summarised.
- What Voxprint says about a voice is kept with that turn, and in the 30-day log when recognising people is set up.
- Lumogis talks to your Home Assistant and nothing else: no new outside address is contacted.
