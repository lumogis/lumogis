// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every page purpose line and (i) help text in one place (LUM-993).
//
// Style (Thomas, 17 Nov 2026, "C, short like A"): say what it does, then why or
// what follows, in at most two short sentences. Plain words: no ids, enum values,
// file paths or shell commands. tests/design/helpCopy.test.ts enforces the shape.
//
// Keys: the top-level key is the page (its Settings slug in camelCase, or `chat`,
// `scope`, `errors`, `devTools`). `page` is the one-line purpose under the title,
// `about` the page's (i) text; any other key is the (i) for a field or action.

export const help = {
  profile: {
    page: "Your sign-in details for this Lumogis.",
    about: "Everyone in the household signs in separately. What you add stays yours unless you share it.",
    role: "Admins can invite people and change household settings. Members can use everything else.",
    password: "Forgot it? Ask a household admin to set a new one for you.",
    signOutEverywhere:
      "Lost a phone, or think someone else is using your account? This signs you out on every phone, tablet and computer at once.",
    deleteAccount:
      "Deletes your account and what Lumogis holds for you, except what you shared with the household, though facts about you go too. You can download a copy first.",
  },
  settings: {
    page: "Everything you can set up in Lumogis, grouped by what it is for.",
  },
  appearance: {
    page: "How Lumogis looks on this device.",
    about: "The choice is kept in this browser only, so each device can look different.",
  },
  notifications: {
    page: "Choose what Lumogis tells you about, and where.",
    about: "Notifications go to this browser or to a phone app. Turn on the ones that matter and Lumogis stays quiet otherwise.",
  },
  facts: {
    page: "What you asked Lumogis to remember about you, and your About you text.",
    about: "Correct, delete or share each fact. Lumogis saves nothing from your chats until you say yes.",
  },
  instructions: {
    page: "Tell Lumogis how you like answers.",
    about: "Lumogis takes this into account in your Lumogis Web chats. Other members can't see it, and you can turn it off.",
  },
  phone: {
    page: "Put Lumogis on your phone, and send links, text and photos to it from other apps.",
    about:
      "Scan the code with your phone, then add Lumogis to its Home Screen. Notifications, voice and offline use need a secure address.",
  },
  browser: {
    page: "Let Lumogis search a marketplace in your own browser and read the offers for you.",
    about: "It opens pages and reads them, and never messages, buys or signs in. The sites' rules forbid it, so your account there is at risk.",
  },
  speakers: {
    page: "Let the speakers at home answer your own questions when they hear you.",
    about: "A speaker needs to hear your voice and find your phone in the same room. Anyone else still gets nothing from your documents or mail.",
  },
  today: {
    page: "Your appointments, reminders, email and what the house needs today, and what Lumogis found this week.",
    about: "The morning message names the same things, except New this week. Lumogis puts this page together without an AI model.",
  },
  lists: {
    page: "Shopping and to-do lists everyone at home can add to and tick.",
    about: "The lists live in Home Assistant, and everyone at home sees all of them. You can also write “put milk on the shopping list” in chat.",
  },
  email: {
    page: "Your mailboxes, the categories Lumogis sorts your mail into, and what matters to you.",
    about: "Lumogis reads your mail to sort it and spot what needs you. It sends mail only if you turn sending on.",
  },
  calendar: {
    page: "Your calendars, which Lumogis reads for you.",
    about: "Lumogis only reads. It never changes your calendar.",
  },
  feeds: {
    page: "News feeds and web pages Lumogis reads for you.",
    about: "Lumogis checks each one on a schedule and adds what is new to your library.",
  },
  paperless: {
    page: "Your Paperless-ngx archive, which Lumogis reads for you.",
    about: "Lumogis checks it on a schedule and adds new documents to your library.",
  },
  connections: {
    page: "Accounts and services Lumogis can use for you, such as a document archive.",
    about: "Keys you save here are stored encrypted on this computer. If you remove one, Lumogis uses the shared key for that service, if there is one.",
  },
  models: {
    page: "Which AI model new chats start with, the models on this computer, and the keys for online AI.",
    about: "Models on this computer keep everything at home. Online AI can be faster or better at some tasks, but what you ask then leaves this computer.",
  },
  privacy: {
    page: "What may leave this computer when people use Lumogis, from nothing at all to questions for online AI.",
    about: "Local only keeps everything here. Each further level allows more: first online lookups, such as web search and reading saved links, and then online AI.",
  },
  apps: {
    page: "Every optional part of Lumogis, and whether it is set up.",
    about: "A part works only once it is set up. Members set up their own email, feeds and Paperless.",
  },
  connectedApps: {
    page: "Keys for other AI apps, such as Claude Desktop. Remove one if a device is lost.",
    about: "Each key stands for you. Keep one key per app, so you can remove one without the others.",
  },
  permissions: {
    page: "Decide what Lumogis may do on its own and what it asks you first.",
    about: "Ask means you approve each action. Do means Lumogis goes ahead and records it in Activity.",
  },
  shared: {
    page: "The documents, chats, notes and entries you have shared with the rest of the household.",
    about: "Stop sharing an item here and it becomes private again. A shared project is managed on its own page.",
  },
  wontLearn: {
    page: "Names you told Lumogis to forget, so it does not learn them again.",
    about: "Remove a name to let Lumogis learn it again from your documents.",
    household: "Names on the household list are never learned for anyone. Each member's own list still applies.",
  },
  activity: {
    page: "What Lumogis did for you and when.",
    about: "Every action Lumogis takes is listed here, including ones it was not allowed to do.",
  },
  online: {
    page: "Which of your chat questions went to an online AI model, last week and this week.",
    about: "Lumogis counts every question it started sending online, even in temporary chats and when the model then failed to answer. The question itself is never kept for this page.",
  },
  export: {
    page: "Download a copy of your documents, notes and settings.",
    about: "The download holds only your own data. Keep it somewhere safe.",
  },
  members: {
    page: "Everyone in the household, and invitations waiting to be used.",
    about: "Admins can invite people, reset passwords and change household settings. Members use everything else.",
  },
  familyFolder: {
    page: "Choose the folder on this computer that your family shares.",
    about: "Folders are shown as Lumogis sees them. /data is the folder chosen when Lumogis was installed.",
  },
  health: {
    page: "Whether everything is running, the last backup, disk space, and a check of your data.",
    about: "Check here first when something seems wrong. Each line says which part needs attention.",
  },
  homeAddress: {
    page: "A secure web address for Lumogis on your home network.",
    about: "Phones need a secure address for voice input, notifications and installing the app.",
  },
  systemMail: {
    page: "The mailbox Lumogis uses to send invitations and password resets.",
    about: "Without it, invitations still work as links you copy and send yourself.",
  },
  knowledgeGraph: {
    page: "The knowledge graph links the people, places and topics in your documents.",
    about: "It needs more memory than the rest of Lumogis. Turn it off and your documents and search still work.",
    reviewQueue: "Lumogis asks here when it is unsure or two entries may be the same, and never merges them itself. You see every member's waiting entries.",
    fineTuning: "These numbers decide how choosy Lumogis is about new entries and links. The defaults suit most households.",
    backgroundChecks: "Once a week Lumogis looks for entries that may be the same and tidies the links. You can start that check yourself.",
  },
  webSearch: {
    page: "Lets members look things up on the web from a chat, through a search service that runs on this computer.",
    about: "Members can search when the level allows it, which every level above Local only does. Searches, for deep research also on Wikipedia, leave from this home's internet address.",
  },
  homeAssistant: {
    page: "Connect Home Assistant, and Frigate if you have it, so Lumogis can answer questions about your home.",
    about: "In chat Lumogis only reads; at a speaker you set up it can also operate ordinary devices. Use a separate Home Assistant user who is not an administrator.",
  },
  textCleaner: {
    page: "Finds names, numbers and addresses in a text, on this computer and without internet access.",
    about: "The privacy level Online AI, cleaned needs it. Without it no question can go online at that level.",
  },
  diagnostics: {
    page: "Technical checks for troubleshooting Lumogis.",
    about: "Useful when someone is helping you fix a problem. Nothing here changes your data.",
  },
  tools: {
    page: "The tools Lumogis and connected services can use, and what each may touch.",
    about: "A list for troubleshooting. Whether a tool may act is set in What Lumogis may do.",
  },
  featureFlags: {
    page: "Switches for features that are still being tried out.",
    about: "Leave these as they are unless someone helping you asks you to change one.",
  },
  safety: {
    page: "Try out what the safety checks would allow or block.",
    about: "Test runs here change nothing. They show how Lumogis would treat a real request.",
  },
  search: {
    about: "Finds documents by name or contents, and your chats, notes, projects, entries and email. Pick a kind or project to narrow it.",
  },
  library: {
    about: "Everything Lumogis has read for you. Upload files here, or connect sources in Settings.",
  },
  capture: {
    about:
      "Notes save as you type, and chat can draw on them unless switched off. Learn adds who they name to What Lumogis knows; pin keeps a note on top.",
  },
  noteChat: {
    about:
      "When this is on, chat can draw on this note in its answers. For example, ask “Who services our boiler?” and chat can answer from a note naming the engineer.",
  },
  approvals: {
    about: "When Lumogis wants to act for you, it asks here first. Approve once, or allow it for good.",
  },
  speakerRequest: {
    about: "A speaker in your home asked to do something. Nothing happens until an admin taps.",
  },
  emailInbox: {
    about: "Lumogis sorts your mail into what needs you, what is good to know and what is done.",
  },
  emailSorted: {
    about: "What you and Lumogis sorted, also without asking. Undo puts it back.",
  },
  map: {
    about: "Everything Lumogis knows as one picture. Choose a name to see what it is linked to and why.",
  },
  entities: {
    about: "People, places and topics Lumogis found. Correct or delete an entry and it learns from that.",
  },
  chat: {
    about: "Ask anything. Lumogis answers from your documents when they help, and says which ones it used.",
    history: "Chats are saved to your account. Open them on any device.",
    keyboard: "Esc stops an answer. Ctrl+Shift+O (⌘+Shift+O on a Mac) starts a new chat.",
    webSearch: "Search the web sends a few words from your message to public search engines from this home's internet address. Your documents and chats are never sent.",
    research: "Deep research sends words written from your question to public search engines and Wikipedia, and opens web pages from this home's internet address. Documents and chats are never sent.",
    historyAbout: "A little while after you stop, Lumogis also keeps a short summary of the chat, which it can recall later. Deleting a chat removes both.",
  },
  scope: {
    about: "Household shows everyone's. Only admins see this switch.",
  },
  devTools: {
    about: "Shows pages for troubleshooting Lumogis. Nothing here is needed day to day.",
  },
  thinking: {
    about: "Some models think before they answer. Lumogis keeps that thinking folded away under the answer, and turning this off only hides it on this device.",
  },
  followUps: {
    about: "After each answer, the same AI suggests up to three next questions: one more request, which an online AI may charge for. Without a graphics card they may not appear.",
  },
  errors: {
    persistent: "If this keeps happening, ask whoever looks after Lumogis to check its Health page.",
  },
} as const;

type Help = typeof help;
export type HelpPage = keyof Help;
export type HelpKey = { [P in HelpPage]: `${P}.${Extract<keyof Help[P], string>}` }[HelpPage];
