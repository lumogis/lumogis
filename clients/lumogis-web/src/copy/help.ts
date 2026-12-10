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
  instructions: {
    page: "Tell Lumogis about yourself and how you like answers.",
    about: "Lumogis takes this into account in your Lumogis Web chats. Other members can't see it, and you can turn it off.",
  },
  phone: {
    page: "Put Lumogis on your phone's Home Screen so it opens like an app.",
    about:
      "Scan the code with your phone, then add Lumogis to its Home Screen. Notifications, voice and offline use need a secure address.",
  },
  email: {
    page: "Your mailboxes, the labels Lumogis sorts your mail into, and what matters to you.",
    about: "Lumogis reads your mail to sort it and spot what needs you. It sends mail only if you turn sending on.",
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
    about: "Keys you save here are stored encrypted on this computer. Remove one and Lumogis stops using that service.",
  },
  models: {
    page: "Which AI model new chats start with, the models on this computer, and whether online AI may be used.",
    about: "Models on this computer keep everything at home. Online AI can be faster or better at some tasks, but what you ask then leaves this computer.",
  },
  apps: {
    page: "Every optional part of Lumogis, and whether it is set up.",
    about: "A part works only once it is set up. Members set up their own email, feeds and Paperless.",
  },
  connectedApps: {
    page: "Keys that let other AI apps, such as Claude Desktop, use your Lumogis memory. Remove one if a device is lost.",
    about: "An app with a key uses Lumogis as you. Make one key per app, so you can remove one without the others.",
  },
  permissions: {
    page: "Decide what Lumogis may do on its own and what it asks you first.",
    about: "Ask means you approve each action. Do means Lumogis goes ahead and records it in Activity.",
  },
  shared: {
    page: "Everything you have shared with the rest of the household.",
    about: "Stop sharing an item here and it becomes private again.",
  },
  wontLearn: {
    page: "Names you told Lumogis to forget, so it does not learn them again.",
    about: "Remove a name to let Lumogis learn it again from your documents.",
  },
  activity: {
    page: "What Lumogis did for you and when.",
    about: "Every action Lumogis takes is listed here, including ones it was not allowed to do.",
  },
  export: {
    page: "Download a copy of your documents, notes and settings.",
    about: "The download holds only your own data. Keep it somewhere safe.",
  },
  members: {
    page: "Everyone in the household, and invitations waiting to be used.",
    about: "Admins can invite people, reset passwords and change household settings. Members use everything else.",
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
    about: "Search finds words and meaning across your documents. To find a note, use the search box on the Notes page.",
  },
  library: {
    about: "Everything Lumogis has read for you. Upload files here, or connect sources in Settings.",
  },
  capture: {
    about:
      "Notes save as you type, and chat can use them unless switched off. Learn adds who they name to What Lumogis knows; pin keeps a note on top.",
  },
  approvals: {
    about: "When Lumogis wants to act for you, it asks here first. Approve once, or allow it for good.",
  },
  emailInbox: {
    about: "Lumogis sorts your mail into what needs you, what is good to know and what is done.",
  },
  entities: {
    about: "People, places and topics Lumogis found. Correct or delete an entry and it learns from that.",
  },
  documentChat: {
    about: "Answers here come only from this document. Ask about something else in the main chat.",
  },
  chat: {
    about: "Ask anything. Lumogis answers from your documents when they help, and says which ones it used.",
    history: "Chats are saved to your account. Open them on any device.",
    keyboard: "Esc stops an answer. Ctrl+Shift+O (⌘+Shift+O on a Mac) starts a new chat.",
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
