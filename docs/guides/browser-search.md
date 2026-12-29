# Lumogis in your browser

A small extension for Chrome and Edge on a computer. You say what you are looking for and what it may cost. Lumogis opens a tab in your browser, searches a site you allowed, opens the offers one after another and lets the model at home read them. You get a list of the offers that fit, cheapest first, and the ones it left out with the reason. You can also [ask for a price check in a chat](#ask-from-a-chat-also-from-your-phone), on your phone too.

This is new. The searches for Facebook Marketplace, eBay and Gumtree have not been tried on the real sites, and it has not been tried in Edge.

## Before you use it: what the sites say

Many sites forbid automatic searching in their rules, also when you are signed in. Facebook does. A site can limit or block your account, and Lumogis can't prevent or undo that. If an account matters to you, search by hand. The panel asks you before the first search on each site. A search you ask for in a chat only goes to a site you have already searched in the panel.

## Set it up

You need a model at home in your Lumogis. An online model is never used to read offers.

Open your Lumogis at its secure address (`https://`) when you make the connection code, if you have one. Over plain `http` the key in the code travels readable on your network.

1. In Lumogis, open **Settings → Lumogis in your browser** and download the extension. Unpack the ZIP file into a folder you keep.
2. In Chrome open `chrome://extensions`, in Edge open `edge://extensions`. Switch on **Developer mode**, press **Load unpacked** and choose the folder `lumogis-browser`.
3. In Lumogis, on the same Settings page, make a connection code and copy it. It is shown once.
4. Press the Lumogis button in your browser's toolbar, paste the code and press **Connect**. Your browser asks whether Lumogis may reach the address of your home. Say yes.

The extension does not update itself. When it no longer fits your Lumogis, it says so: download it again.

## Search

Fill in **Search for**, and if you like **Highest price**, **Distance in km** and **What it has to be** (for example "works, for a person 1.80 m tall"). A site's distance filter in miles is converted from your kilometres. Choose a site and press **Search**. For a site that is not in the list, add it under **Another site**. Chrome then asks for the address with and without `www.`, and Lumogis keeps to the one the site answers with.

On eBay only offers with a fixed price are searched; auctions are left out. The seller's own description of an eBay offer is not read, because it sits in a frame from another site. Each eBay offer in the list says so.

Keep the panel open while a search you started there runs; closing it ends the search and loses what was found so far. **Stop** ends it too, and so does closing the tab or going somewhere else in it. A search reads at most 12 offers, waits at least 5 seconds between pages and opens at most 100 pages a day on one site.

## Ask from a chat, also from your phone

You write what you want to know in a Lumogis chat. The extension on your computer runs the search and the answer appears in the same chat: the usual price range and the best offers. This is new and has not been tried on the real sites either.

### Switch it on

Your privacy level has to allow online lookups, because the search words go to the site. Choose **Local AI + online lookups**, or a level above it, under **Settings → Privacy**. An admin sets the highest level for the household first. At **Local only**, which a new Lumogis starts with, a price check from a chat answers that nothing you ask there goes to a website; a search in the panel still works. **Answer at home** never starts a price check.

Then, on your computer, in the Lumogis panel:

1. Connect the panel to your Lumogis (see [Set it up](#set-it-up)). If you set it up earlier, download the extension again, unpack it into the same folder and press the reload arrow for it on the extensions page.
2. Search each site you want to use once from the panel. Chrome then asks for the site and the panel warns you about it. Facebook Marketplace, eBay and Gumtree work from a chat; other sites don't.
3. Switch on **Start searches from chat**. It is off until you do.

The browser then asks your Lumogis every 30 seconds whether there is a search (with an older Chrome every minute).

### What to write

The whole message has to be the request, and it has to name the site: **Marketplace** (or **Facebook Marketplace**), **eBay** or **Gumtree**. For example:

- check prices for a DJI drone on Marketplace
- how much is a DJI Mini 3 on eBay?
- search Gumtree for a kids bike under $100
- Was kostet eine DJI Drohne auf Marketplace?
- Prüf die Preise für eine Nintendo Switch auf eBay
- Suche bei Gumtree nach einem Kinderfahrrad bis 100 Euro
- price check DJI drone marketplace

A highest price is possible, not needed. You can't give a distance from a chat. It works in a saved chat, not in a temporary one. Without a site name, it is an ordinary message. A request that doesn't clearly ask for a price, such as "find a sofa on Gumtree", is also an ordinary message as long as no browser of yours has asked Lumogis for work (after a restart of Lumogis that takes up to a minute).

### While it runs

- Your computer has to be awake, with Chrome or Edge open. It is best to leave the screen unlocked: whether a locked or covered screen still loads the pages has not been tried.
- The search opens its own window, without taking over what you are doing. It closes when the search is done or stopped, unless its tab then shows something other than the search or an offer. After any other ending it stays, so that you can look, for example to sign in.
- The chat shows how far it is, with **Stop**. One search at a time. If you edit the question of a running search, that search is stopped.
- If no browser takes the search within 10 minutes, or the browser stops answering for 3 minutes, the answer says so. Switching **Start searches from chat** off stops a running search.

### How the answer is worked out

Lumogis works out the prices by rule, not with a model. A usual price is only named from 5 offers with a price on; it is the middle half of them. Offers with a price that is clearly a placeholder, such as 1 or 1234, don't count.

## What it can't do

- It can't write to a seller, buy, pay, follow, save or sign in. It only opens pages, types your search words, sets a price or distance filter, scrolls and reads. It does not type into a field that looks like a bid, a purchase or a message.
- It stops when the site asks you to sign in, wants to check that you are a person or refuses the page. It does not try to get round any of this. The tab stays open for you. A site whose offer pages show such a check in a contact form ends the search too.
- It reads at most about the first 6,000 characters of an offer, and says so when there was more.
- The model can be wrong. Read an offer yourself before you pay, and never pay a deposit or with a gift card to a stranger.
- The panel doesn't save results. After a search has ended they stay until you close the browser. A search from a chat writes its result into that chat.
- The extension doesn't run on a phone, in Firefox or in Safari. From a phone you can only ask in a chat; your computer does the searching. It can't search on a schedule.

## What goes where

The search words go to the site you chose, from your browser and with your account on that site. The text of each offer goes to your own Lumogis, which reads it with the model at home. For a search in the panel, Lumogis does not store or log what you searched for or what was in the offers.

A search from a chat is different. Your message and the answer are part of the chat. Lumogis keeps the search itself (words, site, highest price) apart from the chat only to run it, and removes it about a day after it ends. The offers' titles, prices and links are written into the answer, so from then on they go wherever chat text goes: to the model that answers the later messages of that chat, which can be an online model when you chose one or **Auto** goes online. Lumogis does not log the words, titles or addresses.

The connection code holds a key that lets this browser have offers read, take a search you asked for in a chat and write the offers it found into that one answer. It cannot read your documents, chats or notes. It ends after a year.

## Disconnect

Open **Settings → Lumogis in your browser** on any device and press **Disconnect** next to that browser, for example when a laptop is lost. Changing your password or signing out everywhere disconnects it too. In the panel, **Disconnect** removes the connection from that browser and switches **Start searches from chat** off. To take a site back, remove it in the panel.
