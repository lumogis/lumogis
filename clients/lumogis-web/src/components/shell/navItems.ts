// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The places in Lumogis Web's navigation (LUM-993 Pass 2a). The sidebar and the
// phone bar render from these lists; App.tsx decides which optional items show
// (Lists with Home Assistant, Email once a mailbox is connected, Approvals once something can act).

import {
  BellRing,
  CheckCheck,
  Library,
  ListChecks,
  Mail,
  Map as MapIcon,
  MessageSquare,
  NotebookPen,
  Search,
  Settings,
  Sun,
  type LucideIcon,
} from "lucide-react";

export type NavKey =
  | "chat"
  | "search"
  | "documents"
  | "capture"
  | "reminders"
  | "today"
  | "map"
  | "lists"
  | "email"
  | "approvals"
  | "settings";

export interface NavItem {
  key: NavKey;
  label: string;
  href: string;
  icon: LucideIcon;
}

export const CHAT: NavItem = { key: "chat", label: "Chat", href: "/chat", icon: MessageSquare };
export const SEARCH: NavItem = { key: "search", label: "Search", href: "/search", icon: Search };
export const LIBRARY: NavItem = { key: "documents", label: "Library", href: "/documents", icon: Library };
export const CAPTURE: NavItem = { key: "capture", label: "Notes", href: "/capture", icon: NotebookPen };
export const REMINDERS: NavItem = { key: "reminders", label: "Reminders", href: "/reminders", icon: BellRing };
export const TODAY: NavItem = { key: "today", label: "Today", href: "/today", icon: Sun };
export const MAP: NavItem = { key: "map", label: "Map", href: "/map", icon: MapIcon };
export const LISTS: NavItem = { key: "lists", label: "Lists", href: "/lists", icon: ListChecks };
export const EMAIL: NavItem = { key: "email", label: "Email", href: "/email", icon: Mail };
export const APPROVALS: NavItem = { key: "approvals", label: "Approvals", href: "/approvals", icon: CheckCheck };
// One Settings since LUM-993 Pass 3; household pages live inside it, so there is no Admin item.
export const SETTINGS: NavItem = { key: "settings", label: "Settings", href: "/settings", icon: Settings };

/** Always there, in this order; the phone bar shows these plus More. */
export const CORE_ITEMS: ReadonlyArray<NavItem> = [CHAT, SEARCH, LIBRARY, CAPTURE];

/** Which navigation item a path belongs to. */
export function pathToNavKey(pathname: string): NavKey {
  if (pathname.startsWith("/documents")) return "documents";
  if (pathname.startsWith("/email")) return "email";
  if (pathname === "/lists") return "lists";
  if (pathname.startsWith("/search")) return "search";
  // LUM-161: "What Lumogis knows" is reached from Search; no top-level nav item.
  if (pathname.startsWith("/entities")) return "search";
  if (pathname.startsWith("/capture")) return "capture";
  if (pathname.startsWith("/approvals")) return "approvals";
  if (pathname.startsWith("/reminders")) return "reminders";
  if (pathname === "/today") return "today";
  if (pathname === "/map") return "map";
  if (["/settings", "/me", "/admin", "/audit"].some((p) => pathname === p || pathname.startsWith(`${p}/`))) return "settings";
  return "chat";
}

/**
 * The note editor routes (`/capture/new`, `/capture/device/<id>`, `/capture/<id>`; not `/capture`):
 * on a phone the note fills the screen, so the tab bar is not rendered (LUM-977 step 2b, P4).
 */
export function isNoteEditorPath(pathname: string): boolean {
  return /^\/capture\/[^/]+/.test(pathname);
}

export interface ShellNavInput {
  /** Home Assistant is connected, so there are shared lists (LUM-1198). */
  listsAvailable?: boolean;
  /** A mailbox is connected (LUM-642/655/658 activation signal). */
  emailActive: boolean;
  /** Something that can act is connected, or an item is waiting (Decision 18). */
  canAct: boolean;
  isAdmin: boolean;
  pendingApprovals?: number;
}

export interface ShellNavLists {
  primary: ReadonlyArray<NavItem>;
  secondary: ReadonlyArray<NavItem>;
  tabs: ReadonlyArray<NavItem>;
  more: ReadonlyArray<NavItem>;
  pendingApprovals?: number;
}

/**
 * What the menu shows (LUM-993 Decision 16): the four core places, Reminders, Today and Map always;
 * Lists with Home Assistant; Email
 * once a mailbox is connected; Approvals once something can act; Settings
 * (which holds the household pages for admins). The phone bar keeps the core four and puts the
 * rest in More.
 */
export function buildShellNav({ listsAvailable, emailActive, canAct, isAdmin, pendingApprovals }: ShellNavInput): ShellNavLists {
  const optional: NavItem[] = [REMINDERS, TODAY, MAP];
  if (listsAvailable) optional.push(LISTS);
  if (emailActive) optional.push(EMAIL);
  if (canAct) optional.push(APPROVALS);
  // isAdmin is kept in the input for future items; household pages live in Settings.
  void isAdmin;
  const secondary: NavItem[] = [SETTINGS];
  return {
    primary: [...CORE_ITEMS, ...optional],
    secondary,
    tabs: CORE_ITEMS,
    more: [...optional, ...secondary],
    pendingApprovals: canAct ? pendingApprovals : undefined,
  };
}
