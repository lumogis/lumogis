// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One Settings (LUM-993 Pass 3): the single list of every Settings page — its
// group, title, icon, help text, who may see it, and the old addresses it
// replaces. The menu, the index, the routes and the old-address redirects are
// all built from this list (tests/features/settings/settingsNav.test.ts).
//
// LUM-1061 (LUM-1045 D1–D5): five groups — You · AI models · Privacy and data ·
// Apps · Household (+ For developers). An optional part's page declares
// `requires` (a shell flag): it is listed only once set up, or as an "Add …" row
// (`addLabel`) where this person could set it up. New pages follow the same rule.

import {
  AppWindow,
  Bell,
  BookUser,
  CalendarDays,
  Cloud,
  Download,
  Eraser,
  EyeOff,
  Flag,
  FlaskConical,
  FolderHeart,
  FolderOpen,
  Globe,
  House,
  HeartPulse,
  History,
  KeyRound,
  LayoutGrid,
  Lock,
  Mail,
  MessageSquareText,
  Network,
  Palette,
  Plug,
  Rss,
  Send,
  Share2,
  ShieldCheck,
  Smartphone,
  Sparkles,
  Speaker,
  Stethoscope,
  User,
  Users,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import type { ComponentType } from "react";

import type { MeShellState, ShellQuery } from "../../api/meShell";
import type { help } from "../../copy/help";
import { AdminAppsView } from "../admin/AdminAppsView";
import { AdminAuditView } from "../admin/AdminAuditView";
import { AdminConnectorCredentialsView } from "../admin/AdminConnectorCredentialsView";
import { AdminConnectorPermissionsView } from "../admin/AdminConnectorPermissionsView";
import { AdminDiagnosticsView } from "../admin/AdminDiagnosticsView";
import { AdminFamilyFolderView } from "../admin/AdminFamilyFolderView";
import { AdminFeatureFlagsView } from "../admin/AdminFeatureFlagsView";
import { AdminMcpTokensView } from "../admin/AdminMcpTokensView";
import { AdminOnlineActivityView } from "../admin/AdminOnlineActivityView";
import { AdminSafetyPlaygroundView } from "../admin/AdminSafetyPlaygroundView";
import { AdminSecureAddressView } from "../admin/AdminSecureAddressView";
import { AdminHouseView } from "../admin/AdminHouseView";
import { AdminWebSearchView } from "../admin/AdminWebSearchView";
import { AdminSharedItemsView } from "../admin/AdminSharedItemsView";
import { AdminStopPhrasesView } from "../admin/AdminStopPhrasesView";
import { AdminSystemMailView } from "../admin/AdminSystemMailView";
import { AdminSystemStatusView } from "../admin/AdminSystemStatusView";
import { AdminTextCleanerView } from "../admin/AdminTextCleanerView";
import { AdminUsersView } from "../admin/AdminUsersView";
import { AuditLogView } from "../audit/AuditLogView";
import { PhoneAppView } from "../install/PhoneAppView";
import { BrowserSearchView } from "../me/BrowserSearchView";
import { CalendarView } from "../me/CalendarView";
import { MeAppearanceView } from "../me/MeAppearanceView";
import { MeConnectorsView } from "../me/MeConnectorsView";
import { MeExportView } from "../me/MeExportView";
import { MeFactsView } from "../me/MeFactsView";
import { MeInstructionsView } from "../me/MeInstructionsView";
import { MeMcpTokensView } from "../me/MeMcpTokensView";
import { MeNotificationsView } from "../me/MeNotificationsView";
import { MePermissionsView } from "../me/MePermissionsView";
import { MeProfileView } from "../me/MeProfileView";
import { MeSpeakersView } from "../speaker/MeSpeakersView";
import { MeSharedItemsView } from "../me/MeSharedItemsView";
import { MeToolsCapabilitiesView } from "../me/MeToolsCapabilitiesView";
import { MeOnlineActivityView } from "../me/MeOnlineActivityView";
import { MeWontLearnView } from "../me/MeWontLearnView";
import { FeedsView, PaperlessView } from "../me/SourcesView";
import { KnowledgeGraphPage } from "../me/KnowledgeGraphPage";
import { EmailSettingsView } from "../email/EmailSettingsView";
import { ModelsView } from "../models/ModelsView";
import { PrivacyView } from "../privacy/PrivacyView";

export type GroupId = "you" | "models" | "data" | "apps" | "household" | "developers";
export type Audience = "everyone" | "admin" | "developer";
export type HelpPage = keyof typeof help;
/** A `GET /api/v1/me/shell` flag that says an optional part is set up for this person. */
export type ShellFlag = "email_connected" | "calendar_on" | "feeds_on" | "paperless_on" | "knowledge_graph_on" | "speaker_linked" | "connected_apps_on";

export interface SettingsGroup {
  id: GroupId;
  title: string;
}

export const GROUPS: ReadonlyArray<SettingsGroup> = [
  { id: "you", title: "You" },
  { id: "models", title: "AI models" },
  { id: "data", title: "Privacy and data" },
  { id: "apps", title: "Apps" },
  { id: "household", title: "Household" },
  { id: "developers", title: "For developers" },
];

/** An old address that opens this page, optionally at one of its sections (`#hash`). */
export type OldAddress = string | { from: string; hash: string };

interface EntryBase {
  group: GroupId;
  slug: string;
  title: string;
  icon: LucideIcon;
  /** Written per entry (not derived from the slug): the page's purpose line and (i). */
  helpKey: HelpPage;
  audience: Audience;
  /** Old addresses that now open this page. */
  redirectsFrom: ReadonlyArray<OldAddress>;
  /** Listed only when this shell flag is true (the part is set up for this person). */
  requires?: ShellFlag;
  /** The row's title when `requires` is false and this person could set the part up. */
  addLabel?: string;
}

/** A page that is the same for everyone. */
export interface PlainEntry extends EntryBase {
  Component: ComponentType;
  scope?: never;
}

/** A page with a Mine view and, for admins, a Household view (`?view=household`). */
export interface ScopedEntry extends EntryBase {
  Component?: never;
  scope: { mine: ComponentType; household: ComponentType };
}

export type SettingsEntry = PlainEntry | ScopedEntry;

// Views written before LUM-993 take no props; ComponentType<object> keeps them assignable.
const C = (c: ComponentType<never>): ComponentType => c as ComponentType;

export const SETTINGS: ReadonlyArray<SettingsEntry> = [
  // You
  { group: "you", slug: "profile", title: "Profile", icon: User, helpKey: "profile", audience: "everyone", Component: C(MeProfileView), redirectsFrom: ["/me/profile"] },
  { group: "you", slug: "instructions", title: "How Lumogis answers you", icon: MessageSquareText, helpKey: "instructions", audience: "everyone", Component: C(MeInstructionsView), redirectsFrom: [] },
  { group: "you", slug: "facts", title: "What Lumogis knows about you", icon: BookUser, helpKey: "facts", audience: "everyone", Component: C(MeFactsView), redirectsFrom: [] },
  { group: "you", slug: "appearance", title: "Look and feel", icon: Palette, helpKey: "appearance", audience: "everyone", Component: C(MeAppearanceView), redirectsFrom: ["/me/appearance"] },
  { group: "you", slug: "notifications", title: "Notifications", icon: Bell, helpKey: "notifications", audience: "everyone", Component: C(MeNotificationsView), redirectsFrom: ["/me/notifications"] },
  { group: "you", slug: "phone", title: "Phone app", icon: Smartphone, helpKey: "phone", audience: "everyone", Component: C(PhoneAppView), redirectsFrom: [] },
  { group: "you", slug: "browser", title: "Lumogis in your browser", icon: AppWindow, helpKey: "browser", audience: "everyone", Component: C(BrowserSearchView), redirectsFrom: [] },
  { group: "you", slug: "speakers", title: "Speakers", icon: Speaker, helpKey: "speakers", audience: "everyone", Component: C(MeSpeakersView), requires: "speaker_linked", redirectsFrom: [] },
  // AI models
  { group: "models", slug: "models", title: "AI models", icon: Sparkles, helpKey: "models", audience: "everyone", Component: C(ModelsView), redirectsFrom: ["/me/llm-providers", "/admin/search-settings", "/settings/ai-services", "/settings/search-ranking"] },
  // Privacy and data
  { group: "data", slug: "privacy", title: "Privacy", icon: Lock, helpKey: "privacy", audience: "everyone", Component: C(PrivacyView), redirectsFrom: ["/me/privacy-mode", "/admin/privacy-mode"] },
  { group: "data", slug: "permissions", title: "What Lumogis may do", icon: ShieldCheck, helpKey: "permissions", audience: "everyone", scope: { mine: C(MePermissionsView), household: C(AdminConnectorPermissionsView) }, redirectsFrom: ["/me/permissions", "/admin/connector-permissions"] },
  { group: "data", slug: "shared", title: "Shared with the household", icon: Share2, helpKey: "shared", audience: "everyone", scope: { mine: C(MeSharedItemsView), household: C(AdminSharedItemsView) }, redirectsFrom: ["/me/shared-items", "/admin/shared-items"] },
  { group: "data", slug: "wont-learn", title: "Names Lumogis won't learn", icon: EyeOff, helpKey: "wontLearn", audience: "everyone", scope: { mine: C(MeWontLearnView), household: C(AdminStopPhrasesView) }, redirectsFrom: ["/me/wont-learn"] },
  { group: "data", slug: "activity", title: "Activity", icon: History, helpKey: "activity", audience: "everyone", scope: { mine: C(AuditLogView), household: C(AdminAuditView) }, redirectsFrom: ["/audit", "/admin/audit"] },
  { group: "data", slug: "online", title: "What went online", icon: Cloud, helpKey: "online", audience: "everyone", scope: { mine: C(MeOnlineActivityView), household: C(AdminOnlineActivityView) }, redirectsFrom: [] },
  { group: "data", slug: "export", title: "Download my data", icon: Download, helpKey: "export", audience: "everyone", Component: C(MeExportView), redirectsFrom: ["/me/export"] },
  // Apps
  { group: "apps", slug: "apps", title: "Apps", icon: LayoutGrid, helpKey: "apps", audience: "admin", Component: C(AdminAppsView), redirectsFrom: [] },
  { group: "apps", slug: "email", title: "Email", icon: Mail, helpKey: "email", audience: "everyone", Component: C(EmailSettingsView), requires: "email_connected", addLabel: "Email · Add your mailbox", redirectsFrom: ["/me/email-signals", { from: "/me/email-labels", hash: "labels" }, { from: "/me/relevance", hash: "what-matters" }, { from: "/settings/email-labels", hash: "labels" }, { from: "/settings/what-matters", hash: "what-matters" }] },
  { group: "apps", slug: "calendar", title: "Calendar", icon: CalendarDays, helpKey: "calendar", audience: "everyone", Component: CalendarView, requires: "calendar_on", addLabel: "Calendar · Add", redirectsFrom: [] },
  { group: "apps", slug: "feeds", title: "Feeds and web pages", icon: Rss, helpKey: "feeds", audience: "everyone", Component: FeedsView, requires: "feeds_on", addLabel: "Feeds and web pages · Add", redirectsFrom: ["/me/sources", "/settings/sources"] },
  { group: "apps", slug: "paperless", title: "Paperless", icon: FolderOpen, helpKey: "paperless", audience: "everyone", Component: PaperlessView, requires: "paperless_on", redirectsFrom: [] },
  { group: "apps", slug: "connections", title: "Connected services", icon: Plug, helpKey: "connections", audience: "everyone", scope: { mine: C(MeConnectorsView), household: C(AdminConnectorCredentialsView) }, redirectsFrom: ["/me/connectors", "/admin/connector-credentials"] },
  { group: "apps", slug: "connected-apps", title: "Connected AI apps", icon: KeyRound, helpKey: "connectedApps", audience: "everyone", scope: { mine: C(MeMcpTokensView), household: C(AdminMcpTokensView) }, requires: "connected_apps_on", redirectsFrom: ["/me/mcp-tokens", "/admin/mcp-tokens"] },
  { group: "apps", slug: "knowledge-graph", title: "Knowledge graph", icon: Network, helpKey: "knowledgeGraph", audience: "everyone", Component: C(KnowledgeGraphPage), requires: "knowledge_graph_on", redirectsFrom: ["/admin/knowledge-graph"] },
  { group: "apps", slug: "web-search", title: "Web search", icon: Globe, helpKey: "webSearch", audience: "admin", Component: C(AdminWebSearchView), redirectsFrom: [] },
  { group: "apps", slug: "home-assistant", title: "Home Assistant", icon: House, helpKey: "homeAssistant", audience: "admin", Component: C(AdminHouseView), redirectsFrom: [] },
  { group: "apps", slug: "text-cleaner", title: "Text cleaner", icon: Eraser, helpKey: "textCleaner", audience: "admin", Component: C(AdminTextCleanerView), redirectsFrom: [] },
  // Household (admin)
  { group: "household", slug: "members", title: "Members and invites", icon: Users, helpKey: "members", audience: "admin", Component: C(AdminUsersView), redirectsFrom: ["/admin/users"] },
  { group: "household", slug: "family-folder", title: "Family folder", icon: FolderHeart, helpKey: "familyFolder", audience: "admin", Component: C(AdminFamilyFolderView), redirectsFrom: [] },
  { group: "household", slug: "health", title: "Health and backups", icon: HeartPulse, helpKey: "health", audience: "admin", Component: C(AdminSystemStatusView), redirectsFrom: ["/admin/system-status", { from: "/admin/integrity", hash: "data-check" }, { from: "/settings/data-check", hash: "data-check" }] },
  { group: "household", slug: "home-address", title: "Home address", icon: Globe, helpKey: "homeAddress", audience: "admin", Component: C(AdminSecureAddressView), redirectsFrom: ["/admin/secure-address"] },
  { group: "household", slug: "system-mail", title: "Email Lumogis sends from", icon: Send, helpKey: "systemMail", audience: "admin", Component: C(AdminSystemMailView), redirectsFrom: ["/admin/system-mail"] },
  // For developers (admin + switch)
  { group: "developers", slug: "diagnostics", title: "Diagnostics", icon: Stethoscope, helpKey: "diagnostics", audience: "developer", Component: C(AdminDiagnosticsView), redirectsFrom: ["/admin/diagnostics"] },
  { group: "developers", slug: "tools", title: "Tools and capabilities", icon: Wrench, helpKey: "tools", audience: "developer", Component: C(MeToolsCapabilitiesView), redirectsFrom: ["/me/tools-capabilities"] },
  { group: "developers", slug: "feature-flags", title: "Feature flags", icon: Flag, helpKey: "featureFlags", audience: "developer", Component: C(AdminFeatureFlagsView), redirectsFrom: ["/admin/feature-flags"] },
  { group: "developers", slug: "safety", title: "Safety test bench", icon: FlaskConical, helpKey: "safety", audience: "developer", Component: C(AdminSafetyPlaygroundView), redirectsFrom: ["/admin/safety"] },
];

/** The old address paths of a page, sections dropped. */
export function oldAddressPaths(entry: SettingsEntry): string[] {
  return entry.redirectsFrom.map((o) => (typeof o === "string" ? o : o.from));
}

export function entryBySlug(slug: string | undefined): SettingsEntry | undefined {
  return SETTINGS.find((e) => e.slug === slug);
}

export interface Viewer {
  isAdmin: boolean;
  /** "Show developer tools" is on in this browser. */
  devTools: boolean;
  /** `GET /api/v1/me/shell` and its load state; absent reads as loading. */
  shell?: ShellQuery;
}

function audienceAllows(entry: SettingsEntry, { isAdmin, devTools }: Viewer): boolean {
  if (entry.audience === "everyone") return true;
  if (entry.audience === "admin") return isAdmin;
  return isAdmin && devTools;
}

/** The shell flags when loaded, else `undefined`. */
function shellFlags(viewer: Viewer): MeShellState | undefined {
  return viewer.shell?.state === "ready" ? viewer.shell.flags : undefined;
}

/**
 * Whether a page appears in the menu and the index for this viewer. An optional
 * part (`requires`) is listed when it is set up, or as its Add row when it is not
 * and `addLabel` says this person could set it up. While `me/shell` loads, optional
 * rows stay hidden (LUM-993 D17); if it failed, rows with an Add form are listed
 * under their plain title (the page works either way) and the rest stay hidden.
 */
export function isListed(entry: SettingsEntry, viewer: Viewer): boolean {
  if (!audienceAllows(entry, viewer)) return false;
  if (!entry.requires) return true;
  const state = viewer.shell?.state ?? "loading";
  if (state === "loading") return false;
  if (state === "error") return entry.addLabel !== undefined;
  return shellFlags(viewer)?.[entry.requires] === true || entry.addLabel !== undefined;
}

/** The row's title for this viewer: the Add label when the part is not set up yet. */
export function rowTitle(entry: SettingsEntry, viewer: Viewer): string {
  const flags = shellFlags(viewer);
  if (entry.requires && entry.addLabel && flags && flags[entry.requires] !== true) return entry.addLabel;
  return entry.title;
}

/** The row is shown as its Add row (LUM-1048): its visible title is `entry.title`, its value "Add". */
export function isAddRow(entry: SettingsEntry, viewer: Viewer): boolean {
  return rowTitle(entry, viewer) !== entry.title;
}

/** Whether the viewer may open the page at all (developer pages open from a link with the switch off). */
export function mayOpen(entry: SettingsEntry, { isAdmin }: Pick<Viewer, "isAdmin">): boolean {
  return entry.audience === "everyone" || isAdmin;
}

/** Groups in order with their listed pages, empty groups left out. */
export function listedGroups(viewer: Viewer): Array<{ group: SettingsGroup; entries: SettingsEntry[] }> {
  return GROUPS.map((group) => ({
    group,
    entries: SETTINGS.filter((e) => e.group === group.id && isListed(e, viewer)),
  })).filter((g) => g.entries.length > 0);
}

/**
 * Old address → new address. An old household address (`/admin/...`) of a page
 * with Mine and Household views opens the Household view; an old address with a
 * section lands on it (`#labels`); `/me` opens Profile and `/admin` opens Members.
 */
export function legacyRedirectMap(): Record<string, string> {
  const map: Record<string, string> = { "/me": "/settings/profile", "/admin": "/settings/members" };
  for (const e of SETTINGS) {
    for (const old of e.redirectsFrom) {
      if (typeof old === "string") {
        const household = e.scope !== undefined && old.startsWith("/admin/");
        map[old] = `/settings/${e.slug}${household ? "?view=household" : ""}`;
      } else {
        map[old.from] = `/settings/${e.slug}#${old.hash}`;
      }
    }
  }
  return map;
}
