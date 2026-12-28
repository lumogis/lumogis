# Save to Lumogis (Apple Shortcut)

A Shortcut for iPhone and iPad that puts **Save to Lumogis** in the share menu. It sends links, text and photos to Lumogis as a new note, with a phone key that can do nothing else. How people use it: [Share to Lumogis](../../docs/guides/share-to-lumogis.md).

`build_shortcut.py` is the source. It needs only Python 3 and writes `build/Save to Lumogis.unsigned.shortcut`. Change the script, never the built file. The signed file is not in this repository.

## Sign it

iPhones only import a signed Shortcut, and only a Mac (macOS 12 or later, signed in to iCloud) can sign one:

```
python3 clients/apple-shortcut/build_shortcut.py
cd clients/apple-shortcut/build
shortcuts sign --mode anyone --input "Save to Lumogis.unsigned.shortcut" --output "Save to Lumogis.shortcut"
```

`--mode anyone` lets every iPhone open the file; the default lets only your own contacts open it. The file holds no address and no key: each phone asks for its own when the Shortcut is added. **Never share a Shortcut from a phone that has been set up**, because an iCloud link made there can carry that phone's address and key.

## What it does

1. Trims the address and the key that were typed when it was added.
2. Sorts what was shared, item by item: photos, and everything else (links and words). An item with a link is never asked for its images, which would download the page.
3. Without photos: `POST /api/v1/captures` with `{"text": …}`. With photos: `POST /api/v1/captures` with `{"title": "Photo", "text": …}`, the text being any links or words shared along, then each photo as JPEG to `POST /api/v1/captures/{id}/attachments`.
4. Shows a notification: saved, saved without some photos, or not saved.

When Lumogis cannot be reached, iOS stops the Shortcut and shows its own error. A Shortcut cannot catch that.

`orchestrator/tests/test_apple_shortcut.py` plays these steps against the real routes. It cannot tell whether iOS reads the file as meant, so after a change, sign it and try a link, some text, two photos and Siri on an iPhone.
