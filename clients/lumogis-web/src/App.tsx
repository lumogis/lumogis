// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Entry shell. Wires AuthProvider → RequireAuth → AppShell → react-router-dom.
// Pass 1.1 shipped auth + shell + design-token foundation.
// Pass 1.2 added ChatPage (streaming chat).
// Pass 1.3 added SearchPage; Pass 1.4 ApprovalsPage; Pass 1.5 URL routes + Caddy.
// Admin + Me shells (`lumogis_web_admin_shell` plan): `/me/*`, `/admin/*`.

import { useCallback, useEffect, useMemo, useRef } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { useQuery } from "@tanstack/react-query";

import { AuthAdminRouteRefetch } from "./auth/AuthAdminRouteRefetch";
import { AuthProvider, RequireAuth, useAuth, useUser } from "./auth/AuthProvider";
import { listSources } from "./api/emailSources";
import { EmailAttachmentsPage } from "./features/email/EmailAttachmentsPage";
import { EmailInboxView } from "./features/email/EmailInboxView";
import { RecentlySortedPage } from "./features/email/RecentlySortedPage";
import { isEmailActivated, readCachedEmailActivated, writeCachedEmailActivated } from "./features/email/activation";
import { AppShell, type ShellNav } from "./components/AppShell";
import { AppErrorBoundary } from "./components/AppErrorBoundary";
import { buildShellNav, pathToNavKey } from "./components/shell/navItems";
import { pathToPageWidth } from "./components/shell/pageWidth";
import { useAdminUpdateStatus } from "./api/adminUpdateStatus";
import { useShellState } from "./api/meShell";
import { ListsPage } from "./features/lists/ListsPage";
import { ProjectPage } from "./features/projects/ProjectPage";
import { ChatPage } from "./features/chat/ChatPage";
import { SearchPage } from "./features/memory/SearchPage";
import { ApprovalsPage } from "./features/approvals/ApprovalsPage";
import { CapturePage } from "./features/capture/CapturePage";
import { RemindersPage } from "./features/reminders/RemindersPage";
import { TodayPage } from "./features/today/TodayPage";
import { NoteEditorPage } from "./features/capture/NoteEditorPage";
import { useReceiveShares } from "./pwa/receiveShares";
import { useCaptureOutboxAutoSync } from "./pwa/useCaptureOutboxAutoSync";
import { DocumentChatRedirect } from "./features/documents/DocumentChatRedirect";
import { DocumentsPage } from "./features/documents/DocumentsPage";
import { DocumentDetailView } from "./features/documents/DocumentDetailView";
import { EntityDetailPage } from "./features/entities/EntityDetailPage";
import { EntityListPage } from "./features/entities/EntityListPage";
import { MapPage } from "./features/map/MapPage";
import { SignOutGuard } from "./features/auth/SignOutGuard";
import { useConfirm } from "./components/page/ConfirmDialog";
import { LEAVE_UNSAVED, hasMemoryOnly, isStoring, mayLoseMedia, settleStoring } from "./features/capture/memoryOnlyNotes";
import { InviteRedemptionPage } from "./features/invite/InviteRedemptionPage";
import { ForgotPasswordPage } from "./features/auth/ForgotPasswordPage";
import { ResetPasswordPage } from "./features/auth/ResetPasswordPage";
import { SetupPage } from "./features/setup/SetupPage";
import { OnboardingGate } from "./features/onboarding/OnboardingGate";
import { RouteFlash } from "./components/RouteFlash";
import { SpeakerRequestPage } from "./features/speaker/SpeakerRequestPage";
import { LegacyRedirect } from "./features/settings/LegacyRedirect";
import { SettingsIndex } from "./features/settings/SettingsHome";
import { SettingsLayout } from "./features/settings/SettingsLayout";
import { SettingsPage } from "./features/settings/SettingsPage";
import { useSaveBrowserTimezone } from "./features/me/useSaveBrowserTimezone";
import { legacyRedirectMap } from "./features/settings/settingsNav";

const LEGACY_REDIRECTS = legacyRedirectMap();
import { Toaster } from "./components/ui/sonner";

export function App(): JSX.Element {
  return (
    <BrowserRouter>
      <AuthProvider>
        <Routes>
          <Route path="/invite" element={<InviteRedemptionPage />} />
          {/* LUM-65: siblings of /invite, deliberately OUTSIDE <RequireAuth>.
              Anything under `/*` renders <LoginForm/> for an anonymous
              visitor — and the only visitor these two pages exist for is the
              one who cannot sign in. */}
          <Route path="/forgot-password" element={<ForgotPasswordPage />} />
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          {/* LUM-981: the first-admin setup page, also outside <RequireAuth>. */}
          <Route path="/setup" element={<SetupPage />} />
          <Route
            path="/*"
            element={
              <RequireAuth>
                <AuthAdminRouteRefetch />
                <SignOutGuard>
                  <ShellRoutes />
                </SignOutGuard>
              </RequireAuth>
            }
          />
        </Routes>
      </AuthProvider>
    </BrowserRouter>
  );
}

export function ShellRoutes(): JSX.Element {
  const navigate = useNavigate();
  const location = useLocation();
  const user = useUser();
  const { client } = useAuth();
  const activeKey = useMemo(() => pathToNavKey(location.pathname), [location.pathname]);
  const pageWidth = pathToPageWidth(location.pathname);

  // LUM-642/LUM-655: email is a core opt-in integration — the Email destination
  // appears only once a mailbox is configured. Fail closed (hidden) while the
  // sources query is loading or errors; it pops in ~1 RTT after shell render on
  // a cold load (documented; a persisted-activation follow-up removes the CLS).
  const emailSourcesQ = useQuery({
    queryKey: ["email", "sources"],
    queryFn: () => listSources(client),
  });
  // LUM-658: seed from last-known activation so the Email item renders on the
  // first paint of a cold load; reconcile with the fresh fetch when it resolves.
  const freshEmailActive = emailSourcesQ.data
    ? isEmailActivated(emailSourcesQ.data.sources)
    : undefined;
  const emailActive = freshEmailActive ?? readCachedEmailActivated();
  useEffect(() => {
    if (freshEmailActive !== undefined) writeCachedEmailActivated(freshEmailActive);
  }, [freshEmailActive]);

  // LUM-993 Decision 16: Approvals appears only once something that can act is
  // connected (or an item is waiting); hidden until /api/v1/me/shell answers.
  const shell = useShellState();
  // LUM-1080: admins see the version (and a red mark for a newer release) in the shell.
  const updateStatus = useAdminUpdateStatus();
  const canAct = shell?.can_act === true;
  const pendingApprovals = shell?.pending_approvals;
  const listsAvailable = shell?.lists_available === true;

  const nav = useMemo(
    (): ShellNav =>
      buildShellNav({ listsAvailable, emailActive, canAct, isAdmin: user?.role === "admin", pendingApprovals }),
    [user?.role, listsAvailable, emailActive, canAct, pendingApprovals],
  );

  // LUM-1191: the sidebar, the tab bar, the account menu and the version corner ask, like Back,
  // before they close a note that holds the only copy of a photo or recording.
  const { confirm, dialog } = useConfirm();
  const leaving = useRef(false);
  const handleNavigate = useCallback(
    (href: string): void => {
      // With nothing at risk, the page changes in the same call.
      if (!mayLoseMedia()) {
        void navigate(href);
        return;
      }
      if (leaving.current) return;
      leaving.current = true;
      void (async () => {
        try {
          await settleStoring();
          if ((hasMemoryOnly() || isStoring()) && !(await confirm({ ...LEAVE_UNSAVED }))) return;
          void navigate(href);
        } finally {
          leaving.current = false;
        }
      })();
    },
    [confirm, navigate],
  );

  // LUM-977: waiting notes upload while Lumogis is open, on any page of the signed-in shell.
  useCaptureOutboxAutoSync();
  useReceiveShares();
  useSaveBrowserTimezone(client);

  return (
    // Outer boundary: last-resort net for crashes in the shell/nav itself.
    // Inner boundary (around <Routes>) keeps the nav usable when a page crashes.
    <AppErrorBoundary>
      <OnboardingGate />
      <RouteFlash />
      <Toaster position="top-center" />
      {dialog}
      <AppShell activeKey={activeKey} onNavigate={handleNavigate} nav={nav} accountLabel={shell?.account_label} pageWidth={pageWidth} updateStatus={updateStatus.data}>
        <AppErrorBoundary>
        <Routes>
          <Route path="/" element={<Navigate to="/chat" replace />} />
          {/* LUM-1014: different keys, so React Router never carries one page's state (a temporary
              thread, a pending chat id) into the other. A future route that renders ChatPage must
              pick a key deliberately: a shared key is shared state. */}
          <Route path="/chat/temporary" element={<ChatPage key="temporary" temporary />} />
          {/* LUM-1040: a project's own page. Not ChatPage, so no pending chat state can cross; both
              routes are declared before `/chat/:conversationId?`, which would read "projects" as a
              chat id. */}
          <Route path="/chat/projects/:projectId" element={<ProjectPage />} />
          <Route path="/chat/projects" element={<Navigate to="/chat" replace />} />
          <Route path="/chat/:conversationId?" element={<ChatPage key="saved" />} />
          <Route path="/documents/:documentId/chat" element={<DocumentChatRedirect />} />
          <Route path="/search" element={<SearchPage />} />
          <Route path="/email" element={<EmailInboxView />} />
          {/* LUM-742: nested under /email so no sixth top-level nav item is
              needed — `pathToNavKey` already matches on startsWith("/email"),
              so the Email item stays highlighted here. */}
          <Route path="/email/attachments" element={<EmailAttachmentsPage />} />
          <Route path="/email/sorted" element={<RecentlySortedPage />} />
          <Route path="/capture" element={<CapturePage />} />
          {/* LUM-977: the note editor. `new` and `device` are matched before `:captureId`; the same
              element in all three keeps the open editor alive across its own URL changes. */}
          <Route path="/capture/new" element={<NoteEditorPage />} />
          <Route path="/capture/device/:localId" element={<NoteEditorPage />} />
          <Route path="/capture/:captureId" element={<NoteEditorPage />} />
          <Route path="/reminders" element={<RemindersPage />} />
          {/* LUM-950: what the morning message names, in full. */}
          <Route path="/today" element={<TodayPage />} />
          <Route path="/approvals" element={<ApprovalsPage />} />
          {/* LUM-1198: the household's Home Assistant to-do lists. */}
          <Route path="/lists" element={<ListsPage />} />
          {/* LUM-907: what a Home Assistant speaker handed to this member's phone. */}
          <Route path="/speaker/:requestId" element={<SpeakerRequestPage />} />
          <Route path="/documents" element={<DocumentsPage />} />
          <Route path="/documents/:documentId" element={<DocumentDetailView />} />
          {/* LUM-161: nested under Search (LUM-742 rule) so no new top-level nav
              item is needed — `pathToNavKey` maps /entities* to "search". */}
          <Route path="/entities" element={<EntityListPage />} />
          <Route path="/entities/:entityId" element={<EntityDetailPage />} />
          {/* LUM-1184: everything Lumogis knows as one picture. */}
          <Route path="/map" element={<MapPage />} />
          {/* LUM-993 Pass 3: one Settings. Every page comes from settingsNav. */}
          <Route path="/settings" element={<SettingsLayout />}>
            <Route index element={<SettingsIndex />} />
            <Route path=":slug" element={<SettingsPage />} />
            <Route path="*" element={<Navigate to="/settings/profile" replace />} />
          </Route>
          {/* Old addresses (/me/..., /admin/..., /audit) open their new page. */}
          {Object.entries(LEGACY_REDIRECTS).map(([from, to]) => (
            <Route key={from} path={from} element={<LegacyRedirect to={to} />} />
          ))}
          <Route path="/me/*" element={<LegacyRedirect to="/settings/profile" />} />
          <Route path="/admin/*" element={<LegacyRedirect to="/settings/members" />} />
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
        </AppErrorBoundary>
      </AppShell>
    </AppErrorBoundary>
  );
}
