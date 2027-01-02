# Home Assistant and cameras

> Last reviewed: 2026-12-25
> Verified against commit: 04dcb008

Connect your Home Assistant, and Frigate if you run it, and Lumogis can answer questions about your home in chat: "what happened overnight?", "is the garage open?", "did I lock up?", "who came to the door this afternoon?". In chat Lumogis reads your house, and changes it only on your word in two ways: it can add an item to a shared list when you ask (see [Shared lists](#shared-lists)), and it can save an automation when you press the button on its card (see [Automations from chat](#automations-from-chat)). It does not keep a copy of what it reads. Lumogis can also be the voice assistant of your Home Assistant speakers, which is the one place it can operate an ordinary device: see [Use Lumogis at a speaker](#use-lumogis-at-a-speaker). Those speakers can answer in [Lumogis's own voice](#give-the-speakers-lumogiss-voice).

## What you need

- Home Assistant reachable from the computer Lumogis runs on, for example `http://homeassistant.local:8123`.
- A separate Home Assistant user for Lumogis who is **not an administrator**. In Home Assistant open that user's profile, scroll to **Long-lived access tokens**, create one and copy it. Lumogis sees what that user sees; a token from an administrator works, but **Test connection** will warn that it is more than Lumogis needs.
- Optional: Frigate, with a viewer account (or no sign-in, if you run it on port 5000).

## Connect it

Open **Settings → Apps → Home Assistant** (admins only).

1. Under **Home Assistant**, type the address and paste the token, then **Save** and **Test connection**. The test reads the server's version and time zone, and says whether the token belongs to an administrator.
2. Under **Cameras (Frigate)**, type the address, and the username and password if Frigate asks for them, then **Save** and **Test connection**.
3. If the Frigate address starts with `https://` and uses its own certificate, **Test connection** shows the certificate's fingerprint. Compare it with the one Frigate shows, then **Confirm this certificate**. From then on Lumogis talks only to a server that presents exactly that certificate. If the certificate changes later, Lumogis says so on the page and in the answer, and stops reading the cameras. Run **Test connection**: the page shows the fingerprint you confirmed before and the new one. A new certificate is expected after Frigate was updated or set up again. Compare the new fingerprint with the one Frigate shows, then **Confirm this certificate**. If nothing changed on the Frigate side, choose **Cancel**, because another device could be answering in its place. Until you confirm, Lumogis does not sign in to it.

Each connection has an on/off switch. Turning Home Assistant off hides the two house tools from chat and the **Lists** page from the menu; the saved details stay.

Lumogis can also let **Talk** use your Home Assistant's speech recognition ([below](#talk-with-home-assistants-speech-recognition)).

The tokens and passwords are stored encrypted, never shown again, and used only by Core.

## Cameras Lumogis may not read

Under **Cameras (Frigate)** tick the cameras Lumogis may not read, for example a bedroom. After **Test connection** the page lists your cameras as checkboxes (a Frigate viewer account cannot read the camera list, so then it lists the cameras that were active in the last week, and the "hides nothing" warning is not shown), says how many are excluded and how many are readable, and warns about a saved name that matches no camera ("this exclusion hides nothing").

Home Assistant's own Frigate integration often makes entities with the camera's name, such as `binary_sensor.bedroom_person_occupancy`. So that an excluded camera does not show up through Home Assistant instead, **entities whose name is the camera's name, or starts with it followed by `_`, are hidden too**, and so are log entries that name the camera. Camera entities and motion, occupancy and presence sensors are also hidden when the name shown in Home Assistant starts with the camera's name, in case their entity id was changed. Others, such as a motion sensor with a different name in the same place, are not. **Doors, windows and locks stay visible**: a "Front Door Lock" is not the camera "Front Door", and you should hear when it is open. The blind or lamp beside it is hidden. They stay hidden only when exactly their own name is on the list and Home Assistant has no camera called that, or when nothing in the name of a switch or an untyped sensor tells it from the camera's own things; the answer then says that something is hidden. Commands at a speaker still don't reach anything named like an excluded camera. The rule goes by name, so it can also hide something unrelated that starts with the same word (a `light.driveway_lamp` when `driveway` is excluded). That is the safe side to err on. A hidden name is also missing from answers about a room.

## What a question reads

- **"Is the garage open?"** reads the current state of the things you name, or of the locks, doors, garage and alarm when you name none. "Locks", "doors" or "windows" means every one of them, and a door's lock comes before a camera of the same name. When you ask about all of them, or about none by name, whatever is open, unlocked or offline comes first. With any question about a door, window, lock, garage or the alarm, Lumogis also reads what else is open, unlocked or offline in the home, so "did I lock up?" doesn't miss the patio door. The answer says since when something is open or locked, except when Home Assistant was restarted since: then it doesn't know. A long answer lists 25 things at most and says how many are left out. A tilted window counts as open. A window handle that is a plain sensor in Home Assistant is recognised by what it says ("open", "closed", "tilted") together with its name, which should hold "window", "door" or "handle" (in English or German). A garage door opener that is a plain switch shows only whether the switch is on, not whether the door is open; the answer says so.
- **A question about now is always looked up.** When you ask whether a door, window, lock, garage, gate or the alarm is open, closed or locked, Lumogis reads Home Assistant before the AI answers, in chat and at a speaker. It doesn't answer from an earlier chat or from what it said an hour ago. Lumogis recognises such questions in English and German. For unusual wordings, a question with a photo and other things, such as lights, the AI decides itself when to look. If Lumogis can't read the house, the answer should say so. In what it remembers of earlier chats, Lumogis skips sentences about how something at home was, also in chats from before this version. What you told it on purpose stays, such as where the spare key is or that the shed door should be kept closed. To be sure that something is remembered word for word, save it as a note.
- **"Is a window open in the living room?"** reads the windows in that room, whatever they are called. You can ask by room and by kind of thing: windows, doors, locks, lights, blinds, heating, temperature, humidity, motion, fans, switches, TVs and speakers, vacuums, batteries, leaks and smoke, in English or German. The rooms are Home Assistant's areas and their aliases, so **give every device a room (area) in Home Assistant**. A device also counts for a room when it is named after it, wherever it is placed or without a room at all ("Living room window"); a "Home Office lamp" does not count for the Office. A thermostat's answer includes the temperature it measures. There are no floors: "upstairs" or "downstairs" only means a room when an area or alias is called exactly that; otherwise Lumogis goes by the devices' names and says it may leave some out. When Lumogis answers for one room, and windows, doors or locks you asked about have no room at all, it says how many, so give those a room too. A long answer lists what is open or unlocked first and says how many things it left out. A room also narrows "what happened in the garage?", which reads only that room's things and cameras. A question about a room or a thing that matches nothing reads no log at all.
- **At a speaker**, a kind of thing without a room means the speaker's room ("is a window open?"), and the whole house when that room has none. Doors and locks are never narrowed this way, nor is "all the lights", "the lights in the house" or a device you name in full. Give the speaker a room in Home Assistant too.
- **"What happened overnight?"** reads the Home Assistant log for the period (overnight is 18:00 to 06:00 in Home Assistant's own time zone) and Frigate's detections, and Lumogis, not the model, picks what matters. Doors, locks, alarms and people come first; lights and other detections follow. Automations started by a timer are left out (ask about one by its name to see its runs), and a device that is reachable again after an outage is told as "back online", not as switched or locked; when a night is too long to fit, the answer says how much was left out and how to ask about one camera, one thing or a shorter time.
- People: **Mum is away** or **home** only. Lumogis never reads where a person is beyond that, and never a map position.

Home Assistant devices are matched by their name and entity id, in English for the garage, gate and door rule; devices found by their type (locks, covers, door sensors) work in any language. A name is not translated: a lamp called "Kitchen light" is not found when you ask for the "Küchenlicht". Name your devices in the language you speak to them.

## Camera pictures in chat

When an answer in Lumogis Web mentions something a camera saw, the camera's picture appears under it, with the line the answer read, for example "02:14 Front door camera: person (porch)". Up to four are shown: people when there are any, otherwise the other detections, the newest ones. A run of detections close together counts as one and gets one picture.

- **An answer made on this computer** shows the picture. Lumogis reads it from Frigate each time the answer is opened and the picture first comes on screen, and does not store it. No model looks at it.
- **An answer from an online model you picked** shows a link, **Open in Frigate**, which opens the event in Frigate itself; you need to be able to reach Frigate from your device, and signed in to it if it asks. Lumogis sends no picture to the online model, and reads none for the page.
- **When Auto went online**, there is neither a picture nor a link: the online model never got what the cameras saw.

If the Frigate address is one that only the computer Lumogis runs on can open (such as `localhost`, or a name without a dot such as `frigate`), there is no link, only the line.

Every member can see the pictures of every camera Lumogis may read. A picture disappears from an old answer when Frigate deletes the event, and when an admin excludes its camera. It is shown only in Lumogis Web, never at a speaker.

A camera that is not named after the place you ask about may not be found: ask for the camera by name, or ask what happened overnight.

## Talk with Home Assistant's speech recognition

If one of your Home Assistant voice assistants understands you well, **Talk** in Lumogis can use the same speech recognition. Under **Settings → Apps → Home Assistant → Talk**, turn on **Talk uses Home Assistant's speech recognition**. It is off at first, and the line under the switch says what is used, or why it isn't.

**What is sent.** The recording of what you said in Talk goes to your Home Assistant, and only text comes back. Nothing is answered or switched there, and Lumogis does not keep the recording. Lumogis takes the assistant you marked as preferred, else the next one in the list that has speech recognition it can use, in that assistant's language.

**Only at home.** The engine has to be one that Home Assistant reaches through its **Wyoming** integration, such as Whisper. An online one, such as Home Assistant Cloud, is never used, and neither is Speech-to-Phrase, which knows only fixed commands. The Home Assistant address you saved has to be on your home network: with a public address, or a Tailscale address, nothing is sent.

If the server's speech-to-text is set to one language (`STT_LANGUAGE`) and that assistant listens in another, Lumogis keeps its own model.

When Home Assistant doesn't answer within about ten seconds, or reports an error, Lumogis's own model takes over in the same turn. After a request that got no answer it may leave Home Assistant alone for a minute.

Two limits:

- A Wyoming engine in Home Assistant can itself pass recordings on to an online service, and Lumogis can't see that. If you set up such a bridge for your speakers, leave this switch off, or your recordings leave your home.
- This is only for **Talk**. **Dictate** and voice notes keep using Lumogis's own model.

Which model the engine runs is your choice in Home Assistant, and Lumogis can't see it. A small one may understand you less well than Lumogis does: if Talk stops understanding you, switch it off.

## Shared lists

Every to-do list in your Home Assistant, such as the shopping list, shows on the **Lists** page in Lumogis. Everyone at home can add items and tick them off; ticked items wait under **Ticked** and can be unticked. A change someone else makes shows within about five seconds. Home Assistant is the only place the lists are kept, so without Home Assistant there is no **Lists** in the menu. To make a list, open Home Assistant's settings, choose **Devices & services**, add **Local to-do** and give the list a name. Lumogis does not make, rename or delete lists, and does not remove or rename items.

**Everyone sees every list.** Every to-do list that Home Assistant shows Lumogis's user is visible to every member in Lumogis, and Home Assistant cannot hide a single list from that user. Keep a private list somewhere else.

To stop a list from being changed through Lumogis, add its id (it starts with `todo.`) under **Settings → Apps → Home Assistant → Speakers → Also off limits**. Members can still read it.

### Add from chat

Write, or say with the microphone, something like:

- "put milk on the shopping list"
- "add milk, eggs and bread to the shopping list"
- "add to the shopping list: coffee"
- "setz Milch auf die Einkaufsliste"
- "füge Zucker zur Einkaufsliste hinzu"

Lumogis itself adds the item and answers, for example "Added “milk” to Shopping list." No AI model reads the message, so it works with any model, or none. It works only when the whole message is such a command and names the list, in English or German. "Add these ingredients to the shopping list" is not: name the items. "milk and eggs" without a comma stays one item. Reading, ticking and removing are not done in chat; use the **Lists** page. A question that goes online with names and numbers hidden, after you have checked the text, does not add anything.

Lumogis sends the item to Home Assistant and nowhere else. A list that Home Assistant itself syncs with another service, such as Todoist or Google Tasks, goes there through Home Assistant.

## Automations from chat

Ask in chat, for example "turn off the kitchen light at 11 every night", and Lumogis shows a card. Press **Save automation** and Home Assistant gets the automation. What it can and can't do is in [Do it for me in chat](do-it-for-me.md#automations-for-home-assistant).

It needs Lumogis's own component in Home Assistant, set up with a speaker token as under [Set it up](#set-it-up) (steps 2 to 4; you don't need a speaker). If you have it already, copy the folder `custom_components/lumogis` into Home Assistant again and restart it. Home Assistant must load its automations from `automations.yaml` (`automation: !include automations.yaml` in `configuration.yaml`, as a normal install does).

Lumogis adds the new automation at the end of that file and leaves the rest of the file as it is. When the file holds only `[]`, that line is taken out. If it can't add to the file safely, for example when the list in it is indented, it saves nothing and says so.

Any signed-in member can save one. To change or delete it, open Home Assistant's settings and choose **Automations & scenes**. Lumogis's automations carry the description "Made in Lumogis.". Lumogis does not change or delete them.

- Locks, alarms, garage, gate and door openers and everything under **Speakers → Also off limits** can't be switched by an automation from Lumogis. They are checked when the automation is saved, so a device you put off limits later stays in automations saved before.
- The component in Home Assistant checks locks, alarms, garage, gate and door openers again by their class and their names, on its own. It can't know your **Also off limits** list, which only Lumogis has.
- A device that is unavailable can't be switched by a new automation: an unavailable group doesn't say what is in it. A device that only starts an automation may be unavailable.
- A device an automation switches may set off other automations you have.
- Lumogis records under **Activity** that an automation was saved and which devices it switches.

## Bins and the morning message

The [morning message](morning-message.md) and the **Today** page read the house once: leak, smoke, gas and carbon monoxide alarms, open doors, windows and locks, low batteries and safety sensors that are offline. Bin days come from the calendar of the **Waste Collection Schedule** or **Twente Milieu** integration; other calendars are not read. Nothing is stored.

## What is kept

Lumogis does not copy what it reads from Home Assistant or Frigate: apart from the camera lines described below, no table, and only a minute-long list of names, the server's time zone and the Frigate sign-in held in memory. Answers are kept like any answer in the chat they were given in, so "front door unlocked 22:40" lives in that chat and in chat search, and is deleted with the chat. The summary Lumogis makes of a chat leaves such answers out. The saved list of steps says "Looked at the house" or "Read what happened at home". For an answer that mentions a camera it also keeps, for up to four events each time it looked at the house, Frigate's id of the event, the one line that names what the camera saw, the event's start time and whether it was a person, so the picture or link can be shown again. Never the picture, an address or a sign-in.

What Lumogis reads here stays on this computer when a chat is on **Auto**. If a member picks a named online model themselves and the household privacy level is **Online AI allowed**, that model gets the house results, as it gets documents and email results.

## Locked-down installs

- If the install limits outbound traffic (`LUMOGIS_FF_EGRESS_GUARD_CEILING`), a Home Assistant or Frigate address saved after start-up needs a Lumogis restart before it is allowed.
- If private addresses are refused (`LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS=false`), list the host in `LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST`.
- A reply from Home Assistant or Frigate is never followed to another address.

## When it does not answer

- **"I couldn't see the house"**: Home Assistant is not connected or is switched off. The tools show as unavailable under **Settings → Tools and capabilities** (turn on **Show developer tools** first).
- **"I couldn't read the cameras"**: Frigate did not answer; the Home Assistant part of the answer is still given. A refused sign-in or a changed certificate is named.
- A very busy night is cut to fit; ask about one camera, one thing or a shorter time.

## Use Lumogis at a speaker

Lumogis can be the conversation agent of your Home Assistant voice speakers. Home Assistant keeps listening and playing, and keeps handling exact commands itself ("turn off the kitchen light"); a sentence it does not match goes to Lumogis as text, and Lumogis answers with text, which the assistant's text-to-speech reads out ([Lumogis's own voice](#give-the-speakers-lumogiss-voice) or another). The speaker's answers come from a model **on this computer**, never an online one, whatever the privacy level.

### Set it up

1. Make sure Home Assistant is connected (above).
2. In **Settings → Apps → Home Assistant → Speakers**, make a **speaker token** and copy it (it is shown once). You can have five.
3. Copy the folder `custom_components/lumogis` (from `clients/home-assistant` in the Lumogis files) into the `custom_components` folder of your Home Assistant configuration, and restart Home Assistant (version 2026.12.2 or later).
4. In Home Assistant add the **Lumogis** integration: the address of your Lumogis and the speaker token. A wrong token or a sign-in that is off is named on that screen.
5. In your Assist pipeline choose **Lumogis** as the conversation agent and **leave "Prefer handling commands locally" on**. That is what keeps exact commands inside Home Assistant.
6. **Unexpose what must never be operated.** In Home Assistant, open **Voice assistants** and its **Expose** tab, and remove your locks, your alarm, your garage door switch and every script, scene and automation that reaches them. Unexposing protects a device only from Home Assistant's own matcher, never from Lumogis: Lumogis has its own list (below), and that list is its only guard.
   Also remove people, device trackers, camera sensors, motion, occupancy and presence sensors, and everything from Voxprint and Bermuda: Home Assistant answers "who is home" and "is anyone in the kitchen" itself for anything exposed. Lumogis warns you in Home Assistant's **Repairs** list (under its settings) when any are exposed, and **Submit** there removes them from Assist only. Lumogis checks those kinds only; other camera or location sensors you expose are your call.

The component sends Lumogis the sentence, the conversation id, the language, which speaker and room it came from and, if you run Voxprint, whose voice it heard and when. It never sends your exposed entities or earlier chat. It runs no tools. The only Home Assistant service it calls reloads an automation it has just added for [Automations from chat](#automations-from-chat). The only setting it changes is Assist's Expose list, and only when you submit its repair. If Lumogis is down or slow, the speaker says "Lumogis isn't answering right now", and exact commands still work.

### What a speaker can do

- **Answer** general questions, and read the house when Home Assistant is on (devices, doors, climate and the weather; not what is personal, below). A speaker does not read Lumogis's knowledge unless it recognises who is asking, which is off until you set it up ([below](#let-a-speaker-know-who-is-asking)).
- **Operate ordinary devices**: lights, switches, fans, heating, blinds, media players and vacuums, with a fixed list of actions and ranges. Lumogis checks every device against its own rules on fresh facts from Home Assistant before sending anything. A speaker never calls scripts, scenes or automations. What you can say is [below](#what-you-can-say).
- **Never** operated, whatever is asked: every lock and alarm panel, garage and gate covers, anything named garage or gate, doors, locks and sirens wired up as a switch or cover, and anything on the admin's own list under **Speakers → Also off limits**. Add anything else that opens or unlocks something there. Lumogis finds these by name (English and the German words for garage), by device class and by room, so a generic name such as "Relay 3" outside a Garage room, a wrapper such as a "Change device type" switch around an off-limits one, and names in other languages can slip through: list those yourself.
- **Anything Lumogis knows** (documents, mail, notes, calendars, the knowledge graph, who is home, the cameras) gets "I can't tell who's asking, so please ask me that in Lumogis." No phone is asked, and nothing is kept beyond the ten-minute conversation copy.
- **Ask an admin's phone to approve an action.** When Lumogis has just read the house and is then asked to operate a device (that text could have steered it), or when you chose **Ask on the phone first**, the speaker does not act: a card on the phone says what was said and what would be done, listing every device (a group under its own name), and **Do it** runs it once, every device checked again at that moment (**Close** only leaves the page). A step such as "dimmer" never switches on a light or fan that was turned off in the meantime: it stays off and is named. A device that is offline by then is left out and named too. The speaker says it has asked for approval and that an admin can say yes in Lumogis. It can't know whether the notification arrived: a Lumogis app that was deleted from a phone can still seem to take it. You can remove an old device yourself under **Settings → Notifications**. The request expires after two minutes. While it waits, an admin who may answer also sees **A speaker is waiting for your yes.** at the top of Lumogis, in case the notification got lost.
- **Say what really happened.** After a command in English or German, Lumogis itself, not the model, says what it did or that it asked for approval and an admin can say yes in Lumogis; when it also looked something up, the model's answer may follow what it did. In other languages the model's own words are used. If the model claims something that did not happen, Lumogis says so instead; it recognises this in English and German, and not in every wording.

### What you can say

- **One device or several.** "The desk lamp", "the office lights", "the desk lamp and the ceiling light", "the lights in the kitchen and the living room". One command reaches at most 20 devices; a group counts with all its members.
- **More or less, without a number.** "It's too bright in the office", "make them darker", "a bit warmer", "turn it up", "slower". Lumogis reads the present value and takes a fixed step: brightness 25 percent points (less when the light is already low), volume 10, fan speed 25, temperature 1 °C or 2 °F. Dimming never switches a light off or on; "brighter" or "faster" switches on what is off when all of it is off. "Dim them to 20" sets 20 percent.
- **"It", "them", "both", "all of them"** mean the devices just talked about in the same conversation, also when you answer Lumogis's question "which one?". After a question about the house, or for another recognised person, Lumogis forgets them. Without them, "make them darker" means the lights of the speaker's room, and "turn them off" makes Lumogis ask.
- **Rooms.** Without a room, a command means the speaker's room. "All the lights" means all lights of that room; say "in the whole house" or "everywhere" for the house. With one thermostat or one vacuum in the home, no room is needed. Give your devices and speakers a room in Home Assistant.
- **When in doubt, Lumogis asks.** A socket or plug that you did not call by its name is always asked about, because it may feed a freezer.
- **Leaving something out.** With "all the lights except the desk lamp" Lumogis switches the others only when it is sure which they are. Otherwise it switches nothing and asks which devices you mean.
- **What was not done is said.** When a device is off limits, offline or did not answer, Lumogis does the rest and names it. When Home Assistant does not answer in time, Lumogis says it is not sure.
- A plug or relay with a light word in its name counts as a light, also a "heat lamp". If "the lights" must never switch it, put it under **Speakers → Also off limits**.

What the speaker will read out about the house is limited to devices, doors, climate and the weather. A sensor with "room" or "area" in its name counts as saying where someone is, unless the words are part of a room's own name ("Living room window" when you have a Living Room). Where people are (phones, rooms, calendars, who is home) and camera detections are never read at a speaker. Home Assistant's own to-do sentences still let anyone at a speaker add or tick items on lists you exposed; that is Home Assistant's data.

### Give the speakers Lumogis's voice

Lumogis's Home Assistant component also offers a voice, so your speakers can sound like **Talk** does. It is one voice for the household (`TTS_VOICE` on the Lumogis server). Nothing changes until you choose it.

1. Spoken answers must be on in Lumogis (`TTS_BACKEND=speaches`).
2. Copy the folder `custom_components/lumogis` into Home Assistant again if yours is older, and restart Home Assistant.
3. In Home Assistant open the assistant your speakers use and choose **Lumogis** under **Text-to-speech**.
4. **Keep one assistant on Piper** (or another voice that Home Assistant reaches through its **Wyoming** integration). Its voice takes over when Lumogis can't speak, and for languages Lumogis doesn't speak. Without such an assistant nothing takes over.

**When the other voice speaks.** When Lumogis is off, busy, too slow, or its voice is not ready, the rest of the answer is spoken by the other voice, and after some of these failures Lumogis is left alone for a minute. German is spoken by Piper. The other voice is the one an assistant of yours uses for that language, your preferred assistant first. For a language no assistant uses, it is another voice of a Wyoming engine that one of your assistants uses. A Wyoming engine that no assistant uses is never asked, because it could pass your answers on to an online service. An online voice, such as Home Assistant Cloud, is never used. With no other voice at all, Lumogis reads every language itself, and when it can't, the speaker stays silent.

**Good to know**

- The first answer after a few quiet minutes starts a little later, while the voice is loaded.
- `tts.speak` with this voice takes `en`, not `en-GB`.
- After changing `TTS_VOICE` or the other voice, reload the Lumogis integration, or Home Assistant may repeat sentences it kept in the old voice.
- `cache: false` under `tts:` in Home Assistant counts for this voice too, also when the other voice takes over.
- Home Assistant keeps spoken sentences as sound files unless you set that, whichever voice speaks. With this voice, files from before a restart or an outage are not used again, but they stay. The Home Assistant action `tts.clear_cache` deletes them.
- If the other voice's server is away when Home Assistant starts, languages only it speaks are missing from the list until it is back. A language you already chose for an assistant with the Lumogis voice stays, and Lumogis reads it itself until then.
- When the other voice fails too, Home Assistant may write the message into its own log.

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
- A **text-to-speech engine that runs at home**, such as Piper or [Lumogis's own voice](#give-the-speakers-lumogiss-voice). An online one would be sent the personal answers.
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

### What Activity shows

**Activity** lists what speakers switched: which speaker, which devices, what changed, whether it worked and whether someone approved it on a phone. **Every member of the household sees these entries** on their own Activity page. They never say what was said or who spoke. They are kept as long as the rest of Activity, which today has no end date.

Commands that Home Assistant carries out itself never reach Lumogis, so they are not on Activity.

### Things to know

- Switching Home Assistant off in Lumogis stops the speaker's house tools; it still answers general questions. To silence the speakers entirely, remove their tokens.
- With **Ask on the phone first**, every command that reaches Lumogis waits for a tap. Commands Home Assistant carries out itself (**Prefer handling commands locally**) never reach Lumogis, so neither this setting nor Lumogis's off-limits list applies to them. What limits those is Home Assistant's **Expose** list.
- A speaker's model must be on this computer and able to use tools; the Speakers page says when it is not. Without one, exact commands still work through Home Assistant and everything else gets "I couldn't answer that just now."
- Voice conversations are kept as a short copy for ten minutes so a follow-up works, then deleted. Nothing a speaker says is saved as a chat, remembered or summarised.
- What Voxprint says about a voice is kept with that turn, and in the 30-day log when recognising people is set up.
- Lumogis talks to your Home Assistant and nothing else: no new outside address is contacted.
