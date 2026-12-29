<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- Copyright (C) 2026 Proptagon Pty Ltd -->

# Lumogis for Home Assistant

This is Lumogis's own Home Assistant component. It makes Lumogis a conversation
agent for Assist: a sentence Home Assistant does not match itself goes to your
Lumogis as text, and Lumogis answers with text. Home Assistant listens and plays
the sound.

It also offers a text-to-speech voice called **Lumogis**: the voice your Lumogis
speaks with. When Lumogis can't speak, or for a language it doesn't have, another
voice at home takes over: one that an assistant of yours uses and Home Assistant
reaches through its Wyoming integration, such as Piper. Never an online one.

It offers one service, `lumogis.save_automation`, used when a member presses
**Save automation** in Lumogis's chat. The call carries a one-time number only:
the component fetches the automation from your Lumogis, checks it (never a lock,
an alarm, or a garage, gate or door opener as something to switch), adds it to
the end of `automations.yaml` and loads it.

The component runs no tools. The one Home Assistant service it calls is
`automation.reload`, for the automation it has just added. The only
setting it changes is Assist's Expose list, and only when you submit its repair.
It warns you under Settings, Repairs when Assist can say who is home, because
anyone at a speaker could ask. When Voxprint and Bermuda are installed, it also
tells Lumogis whose voice they heard; Lumogis checks that against Home Assistant
itself before it answers anything personal. Keep
"Prefer handling commands locally" on in your Assist pipeline, so exact device
commands are still handled by Home Assistant and never reach Lumogis.

## Install

1. Copy the folder `custom_components/lumogis` into the `custom_components`
   folder of your Home Assistant configuration (Home Assistant 2026.12.2 or later).
2. Restart Home Assistant.
3. In Lumogis, open Settings, Apps, Home Assistant, Speakers and create a speaker token.
4. In Home Assistant, add the Lumogis integration. Enter the address of your
   Lumogis and the token.
5. In your Assist pipeline, choose Lumogis as the conversation agent and leave
   "Prefer handling commands locally" on.
6. To have the speakers answer in Lumogis's voice, choose **Lumogis** as the
   text-to-speech there, and keep one assistant on Piper.

The full guide is in `docs/guides/home-assistant.md`.

## License

AGPL-3.0-only, like the rest of Lumogis. See the `LICENSE` file at the top of the repository.
