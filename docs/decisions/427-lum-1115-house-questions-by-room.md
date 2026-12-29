# ADR-427: Questions about the house by room

**Status:** Finalised
**Created:** 2026-12-25
**Decided by:** the household owner (scope; doors and locks at a speaker), design in planning
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1115
**Extends:** [ADR 373](373-lum-908-read-the-house.md), [ADR 374](374-lum-907-ha-conversation-agent.md), [ADR 376](376-lum-1120-speaker-knowledge-boundary.md)

## Context

`house_state` and `house_timeline` found things by their Home Assistant name only, so a window called "Left sash" in the living room was not found by its room. Commands at a speaker already read the rooms (areas) from Home Assistant. The owner approved questions by room: a question without a room at a speaker means the speaker's room, and floors ("upstairs") are left out.

## Decision

Both tools take an optional `room`. Core, not the model, turns the words into devices (`services/house/rooms.py`). It matches the room by its Home Assistant name or alias and a kind of thing ("window", "lights") by domain, device class and name, and it also understands a room inside the thing's own words ("living room window").

**A missing thing is worse than an extra one.** "All closed" while a window is open is the worst answer this can give, and an extra line names its device, kind and room.

- Names and kinds are joined. A device called exactly like the question comes first, but it is the only answer only when the words are neither a kind nor a room and a kind.
- A thing counts for a room when it is placed there, or when it is named after it and not after a room with a longer name ("Home Office lamp" is not in the Office). Cameras follow the same rule.
- Open and unlocked things come first, and a cut list says how many were left out. This now also holds for the summary of doors and locks.
- An answer for one room says how many of the windows, doors and locks asked about have no room in Home Assistant.
- "Upstairs" means a room only when one is called exactly that. Otherwise Core goes by the names and says it may leave some out.
- A room Home Assistant does not have is "not found", unless a device or camera carries that name.

**At a speaker**, a kind without a room means the speaker's room, or the whole house if that room has none. These stay about the whole house: a device named in full, a question that names nothing ("did I lock up?"), "all" or "in the house", and doors and locks, because "closed" about the patio door must not hide an unlocked front door.

**A question about a room never reads the whole house's log**, and never another room's camera. Every room answer is taken from the list that already leaves out the excluded cameras. Motion, presence and camera entities that were renamed in Home Assistant are now also left out by their visible name.

**An excluded camera does not hide a door, window or lock** (decided by the owner on 2026-12-27). "Front Door Lock" is not the camera "Front Door", and hiding it could make an open door go unsaid. It stays in every answer and keeps every change of its state in the log. What the camera itself makes (its entity, motion, occupancy, counts, its switches) stays hidden. A door or lock excluded by exactly its own name, when Home Assistant has no camera called that, stays hidden too, and so does a switch or untyped sensor that nothing in its name tells from the camera's own; the answer says so. This is about answers: commands still leave out everything named like an excluded camera.

At a speaker the words "room" and "area" made a sensor personal by name. They no longer do when they are part of a room's own name ("Living room window"). The other rules about personal things apply as before.

When rooms cannot be read, both tools go by name as before and say so.

## Alternatives considered

- **Let the model choose from a list of devices per room:** the list costs context on every turn, and a small model picks badly.
- **A new tool for rooms:** a third house tool to confuse with the two there are.
- **Always answer for the whole house and name the rooms:** simpler, but the owner chose the speaker's room.
- **Leave out a room's name at a speaker when it holds a member's name ("Emma's Room"):** nobody would know which window is open, and the name does not say where Emma is.
- **Floors:** left out by the owner.

## Consequences

- Commands understand room names better too: articles, aliases and names written together. Which devices are off limits does not change.
- A window hidden in Home Assistant is found only by its full name. A lamp or blind whose id starts with an excluded camera's name is missing from room answers without a word; the guide says so. Doors, windows and locks are not.
- Kind words exist in English and German. A German compound in the question ("Wohnzimmerfenster") goes by name only.
- Two rooms in one phrase are "not found"; the model has to ask twice.
- Timeline lines do not name the room yet.
- The house part of a morning message can use the same kinds and rooms.

## Revisit conditions

- A household asks for floors, or for kind words in another language.

## Status history

- 2026-12-25: drafted in planning; revised after two plan reviews and three code reviews
- 2026-12-25: finalised by verification, the implementation matches the decision
- 2026-12-27: amended after the test at home: doors, windows and locks stay visible beside an excluded camera of the same name; a question about all doors or windows also names whatever else is open, unlocked or offline
