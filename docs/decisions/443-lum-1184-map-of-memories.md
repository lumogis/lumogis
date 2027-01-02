# ADR-443: The map of memories keeps every entry in its place and draws links only for what is chosen

**Status:** Finalised
**Created:** 2026-12-27
**Last updated:** 2026-12-27
**Finalised by:** verification 2026-12-27 (claude-opus-5-6)
**Decided by:** the owner approved a clickable draft and chose how islands are named (27 December 2026); design by exploration and planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Tracker:** LUM-1184
**Related:** [ADR 266](266-lum-161-entity-browser.md) (What Lumogis knows), [ADR 345](345-lum-196-entry-connections-map.md) (Connections; its line about a whole-graph page is superseded here), [ADR 272](272-lum-966-entity-delete-wont-learn.md) (Hide)

## Context

Members could browse entries as a list and see one entry's connections, but not walk through everything Lumogis knows. ADR 345 ruled out a picture of the whole graph: drawing every link gives a tangle that explains nothing. Such pictures also tend to look different at every visit.

## Decision

1. **One page, Map, with everything the member may see:** entries as shapes, and the documents, chats and notes that mention them as dots around them. An entry without an item the member can open is not on it.
2. **The same rules decide who sees what.** One Core route reads the Postgres tables behind "Mentioned in" and "Connections" through the same SQL building blocks, so the counts agree in every graph mode. Notes show only for their owner.
3. **Links are drawn only for what is chosen,** each with its reason in a panel.
4. **Everything keeps its place.** The browser works out the arrangement on the first visit; Core remembers it per member as two whole numbers per entry. New entries go to the nearest free spot beside their strongest companion and nothing else moves, however many there are. After big growth the page offers to arrange again; it never does so by itself.
5. **Islands form from what appears together** and carry the names of their two best-known entries. Where two names don't fit, one is shown, or none until the member zooms in.
6. **The drawing is the client's own canvas code,** without a graph library. A list shows the same entries as text, and everything can be reached with the keyboard.

## Alternatives considered

- **Working out places at every visit:** one new document can rearrange everything.
- **Remembering places in the browser:** phone and computer drift apart.
- **Arranging afresh when more than half of the entries are new:** moves what the member already knows, most often in the first weeks. Rejected in plan review.
- **Sigma.js with graphology, Cytoscape.js:** strong at drawing many links, which this map doesn't. Islands, labels and clouds would be our own code on top.
- **Names for islands from the model at home:** some would be wrong, and it needs a model. Possible later.
- **Fixed areas such as Health or School:** nothing in the data says so.

## Consequences

- **Easier:** exploring without knowing what to search for. Duplicates and wrong entries become visible and can be opened and corrected.
- **Harder:** a new kind of evidence has to be added to the map's answer as well as to the lists.
- Places are left out of a member's export, because the map arranges itself again. Deleting, merging, un-sharing or hiding an entry, and removing a member, also removes the places.
- The date on an item is when Lumogis read it, not when something happened.
- The whole answer is loaded at once, limited to the 3,000 entries mentioned most and the newest 10,000 items.
- **Measured** with 3,000 entries, 10,000 items and 40,000 relations: answer in 0.5 to 0.6 seconds, about 340 KB compressed; first arrangement about 1.4 seconds; one drawn frame up to 29 ms on a computer without graphics acceleration.
- The filter that picks the relations is written so that Postgres keeps it a filter. As a join, the same query took more than a minute.

## Revisit conditions

- If households pass the limits, load the map by area instead of raising them.
- If zooming is not smooth on real phones, draw the land once and reuse it, or move the drawing to WebGL.
- If dates of events, places or family relations are stored, add them to the same answer.

## Status history

- 2026-12-27: Draft created in exploration.
- 2026-12-27: Plan review: never arrange by itself once anything has a place.
- 2026-12-27: Finalised by verification; the implementation confirmed the decision. The one-name fallback for islands was added after looking at the phone.
