# ADR-428: Camera pictures in chat are fetched when shown and never stored
**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** the owner (22 and 25 December 2026); design by planning (claude-opus-5-6), with critiques by claude-sonnet-5-6 and ChatGPT
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1112
**Related:** [ADR 373](373-lum-908-read-the-house.md) (reading the house)

## Context

ADR 373 lets chat answer questions about the house from Home Assistant and Frigate in text only, and names a proxied picture, fetched on view and never stored, as the next step once a household asks for it. The owner asked for it: "Who came to the door?" should show the picture. With an online model there should be a link to Frigate instead.

## Decision

The answer's saved step list gains, on the house timeline step, up to four **references** to Frigate events: the event id and the line of text the model read, when it began and whether it was a person. Never a picture, an address or a sign-in. Core picks them from the camera lines the model really got: people only when there are people, otherwise the other detections, the newest first. The page applies the same rule once more over the whole answer, because an answer may look several times.

Lumogis Web shows them under a finished answer. When the answer was made **on this computer**, it asks Core for each picture when it first comes on screen; Core checks the member's session, that the house connection is on and that the event's camera is not excluded, reads the picture from Frigate and passes it on with `no-store`. When the answer was made **online**, the page shows a link to Frigate's own page for the event, and no picture is requested. That is the case when a member picked an online model. When Auto went online, the model never gets camera lines (ADR 373), so there is neither a picture nor a link.

No model looks at a picture, local or online. Pictures and references never enter a chat's history, so switching a chat to an online model sends none.

## Alternatives considered

- **Storing the picture with the chat:** would keep camera pictures longer than Frigate does.
- **Letting a local model look at the picture:** the owner wants it only shown.
- **Binding a picture to the chat message that names it:** every member may ask about every camera Lumogis may read, so the extra check protects nobody, and temporary chats have no saved message.
- **Saving Frigate's address in the step:** it would go stale and travel with exports; the link is made when it is shown.
- **A second address setting for links:** the saved address already opens on the home network and over a private network connection. Where it is a name only the server knows, no link is shown.

## Consequences

- A picture disappears from an old chat when Frigate deletes the event, and when an admin excludes its camera.
- Saved steps now name what a camera saw (one line per event), like the answer text beside them.
- Core passes camera pictures through its own memory for the length of one request.
- Several pictures at once must not trip Frigate's own sign-in limit, so Core signs in once and the others wait for it.
- An older chat app that uses the `/v1` address gets the references and the note about pictures, but shows none.
- The link format is Frigate's own; it was read in Frigate's source and is still to be tried on a household's Frigate.

## Revisit conditions

- Child or guest roles arrive: decide who may see which camera.
- A model should describe a picture: that needs its own decision.
- A household's Frigate address opens for Core but not for phones: add an address for links.

## Status history

- 2026-12-25: Draft created with the plan
- 2026-12-25: Auto online spelled out, and the choice made over the whole answer, after two independent plan reviews
- 2026-12-25: Finalised by verification. Tried with a real Home Assistant, a recorded invented night and drawn pictures
