# Share to Lumogis

Save a link, some text or photos to Lumogis from any app. Each one becomes a new note on the **Notes** page, seen only by you.

- [iPhone and iPad](#iphone-and-ipad)
- [Android](#android)
- [Computer browser](#computer-browser)
- [Away from home](#away-from-home)

## iPhone and iPad

iPhones let only some apps into the share menu, so Lumogis uses a Shortcut, in Apple's own Shortcuts app.

### 1. Create a phone key

On the iPhone, open Lumogis and go to **Settings → Phone app**. Under **Phone keys**, give the phone a name and tap **Create a phone key**. Leave the page open: it shows the address and the key you need in step 2. The key is shown only once.

**Use the secure address if your home has one.** It starts with `https://`; an administrator turns it on under **Settings → Home address** ([how it works](../deployment/remote-access.md#secure-address-at-home)). An address that starts with `http://` is meant for your home network only, because it sends your notes and the key unencrypted. In another network, such as a hotel's, a different device can have the same address, and the Shortcut would send both to it. With the secure address the iPhone notices that and sends nothing. If you have only an `http://` address, use the Shortcut at home only.

A phone key can save new notes and photos to your account and nothing else. It can't read your notes, chats or documents. As with any note, Lumogis opens the links in what the key saves if your privacy level allows online lookups, and those websites then see your home's internet address. It stops working after a year. If you lose the phone, revoke its key on the same page; that works at once. Changing your password or signing out everywhere ends your phone keys too.

### 2. Add the Shortcut

If someone in your household has a Mac, it can make the ready-built Shortcut: see [Sign it](../../clients/apple-shortcut/README.md#sign-it). Send the file to the iPhone, for example with AirDrop, open it, and answer its two questions with the address and the key.

Without a Mac, build it by hand in the Shortcuts app. This short version saves links and text; for photos, use the ready-built one.

1. Tap **+** and name the Shortcut **Save to Lumogis**.
2. Add the action **Get Contents of URL**. As the URL, enter your Lumogis address followed by `/api/v1/captures`, for example `https://kq7f3r2a….homes.lumogis.app/api/v1/captures`.
3. Open the action's options. Set **Method** to **POST**. Under **Headers**, add `Authorization` with the value `Bearer`, a space, and your phone key. Set **Request Body** to **JSON** and add a text field named `text` with the variable **Shortcut Input** as its value.
4. Add the action **Show Notification** with the text `Sent to Lumogis`.
5. Open the Shortcut's details (the **ⓘ** button) and turn on **Show in Share Sheet**. Accept **URLs** and **Text** only. For no input, choose **Ask For** and **Text**.

**Do not share the Shortcut from a phone where it is set up.** The copy can contain your address and your phone key, and anyone who has the key can add notes to your account. To give the Shortcut to someone else, send them the original file, or let them build their own, with their own key. If you did share it, revoke the key in **Settings → Phone app** and create a new one.

### 3. Use it

In any app, tap **Share**, then **Save to Lumogis**. Photos shared together with a link or some text are saved in one note. The first time, the iPhone asks whether the Shortcut may connect to Lumogis and to devices on your network: allow both.

It also works without sharing anything; it then asks what to save:

- **Siri:** say "Save to Lumogis".
- **Action button:** iPhone **Settings**, Action Button, Shortcut.
- **Back Tap:** iPhone **Settings**, Accessibility, Touch, Back Tap.
- **Home Screen:** add a Shortcuts widget.

### When it doesn't save

| What you see | What to do |
| --- | --- |
| **Not saved. Check the phone key** | Lumogis may still be starting or its database may be down: try again in a minute. If it keeps happening, the key was revoked, is more than a year old or was mistyped: create a new key and enter it in the Shortcut. |
| **Saved, but some photos could not be added** | Each photo can be up to 10 MB. |
| An error from the Shortcuts app, such as "Could not connect to the server" | The phone can't reach Lumogis. Nothing was saved, and the Shortcut does not try again later. See [Away from home](#away-from-home). |

## Android

Install Lumogis on the phone first: open **Settings → Phone app**. Installing needs the [secure address](../deployment/remote-access.md#secure-address-at-home). Then, in any app, tap **Share** and pick **Lumogis**. Links, text and photos (JPEG, PNG or WebP, up to 10 MB each) open in Lumogis, which asks **Save this to your notes?** Tap **Save note**. Lumogis asks because a website can send things to the same place; if you did not share it yourself, choose **Don't save**.

Without a connection to Lumogis, what you shared waits on the phone. The next time you open Lumogis with a connection, open **Notes** to save it. If photos are shared without any words and the phone has no room for them, they wait there too: let waiting notes upload, or remove some photos or recordings, then save them. No phone key is needed.

If Lumogis was on the phone before photo sharing was added, Chrome updates it by itself within a few days. To have it now, remove Lumogis from the phone and install it again.

## Computer browser

A bookmark can save the page you are looking at: its link, its title and any text you selected (up to 4,000 characters). It opens a small window that shows them; click **Save note**. If you are signed out, sign in there first; nothing is lost.

The link and the text stay in your browser until you click **Save note**; they do not appear in Lumogis's log.

Open **Settings → Phone app** in Lumogis on the computer, at the address you want the bookmark to use, and drag the **Save to Lumogis** button to the bookmarks bar.

- **Chrome:** show the bar with Ctrl+Shift+B (Cmd+Shift+B on a Mac).
- **Edge:** show the favorites bar with Ctrl+Shift+B (Cmd+Shift+B on a Mac).
- **Firefox:** show the bookmarks toolbar with Ctrl+Shift+B (Cmd+Shift+B on a Mac).
- **Safari:** choose **View**, then **Show Favorites Bar**.

Some sites block bookmarks like this one, and then nothing happens when you click it. Copy the page's address into a new note instead. If no window opens on any site, allow pop-ups for the site you are on. On a phone, use the share menu instead.

## Away from home

The Shortcut, the Android app and the bookmark reach Lumogis at the address you gave them. A home network address works only on your home network. To save things on the go, the phone needs a way into your home network, such as a VPN you already run: see [Remote access](../deployment/remote-access.md#away-from-home). Do not forward ports on your router for this. For the Shortcut, use the secure address (`https://`) here, not one that starts with `http://`: see [step 1](#1-create-a-phone-key).

Without one:

- **iPhone and iPad:** the Shortcut shows an error and nothing is saved. Share it again at home.
- **Android:** what you shared waits on the phone.
