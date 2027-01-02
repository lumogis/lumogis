// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Phase 4C — enrol this browser for Web Push via user gesture only.
// Phase 4D — SW push + notificationclick in `src/pwa/sw.ts` + `src/pwa/swPush.ts` — see README.

import { useCallback, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  deleteWebPushSubscription,
  formatWebPushUserMessage,
  getVapidPublicKey,
  listWebPushSubscriptions,
  patchWebPushSubscription,
  subscribeWebPush,
  type WebPushSubscriptionRedacted,
} from "../../api/webPush";
import { ApiError } from "../../api/client";
import { PHONE_SETUP_DOC_URL } from "../../copy/docLinks";
import { describeError, type DescribedError } from "../../copy/errors";
import { useAuth } from "../../auth/AuthProvider";
import { forgetPushRestore } from "../../auth/clientStateBoundary";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorDetails } from "../../components/page/ErrorDetails";
import { PageSection } from "../../components/page/PageSection";
import { RowActions } from "../../components/page/RowActions";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { Label } from "../../components/ui/label";
import { formatDateTime } from "../../util/formatTimestamp";
import {
  createBrowserPushSubscription,
  isWebPushSupported,
  PushSubscribeError,
} from "../../pwa/webPushBrowser";

const VAPID_QK = ["notifications", "vapid-public-key"] as const;
const SUBS_QK = ["notifications", "web-push-subscriptions"] as const;

const PUSH_SUBSCRIBE_COPY =
  "Lumogis couldn't turn on push in this browser. Check the browser's notification permission and try again.";

/** Page copy first (web-push 503 and 401), then the shared sentence. Never the server's own text. */
function describePush(e: unknown, action: string): DescribedError {
  const described = describeError(e, { action });
  if (e instanceof PushSubscribeError) return { ...described, message: PUSH_SUBSCRIBE_COPY };
  if (e instanceof ApiError) {
    const own = formatWebPushUserMessage(e.status, e.detail);
    if (own) return { ...described, message: own };
  }
  return described;
}

/** A line under the button: a plain sentence, plus raw details (admins only) when it is an error. */
interface ActionNote {
  text: string;
  details: string | null;
}

function errorNote(e: unknown, action: string): ActionNote {
  const d = describePush(e, action);
  return { text: d.message, details: d.details };
}

export function PushOptIn(): JSX.Element {
  const { client, status } = useAuth();
  const qc = useQueryClient();
  const supported = useMemo(() => isWebPushSupported(), []);

  const [busy, setBusy] = useState(false);
  const [actionNote, setActionNote] = useState<ActionNote | null>(null);
  const [notifPermission, setNotifPermission] = useState<NotificationPermission>(() =>
    typeof Notification !== "undefined" ? Notification.permission : "denied",
  );

  const authed = status === "authenticated";

  const vapidQ = useQuery({
    queryKey: VAPID_QK,
    queryFn: () => getVapidPublicKey(client),
    enabled: authed && supported,
    retry: false,
  });

  const subsQ = useQuery({
    queryKey: SUBS_QK,
    queryFn: () => listWebPushSubscriptions(client),
    enabled: authed && supported,
    retry: false,
  });

  // describeError pretty-prints the details, so describe once per error, not per render.
  const vapidError = useMemo(
    () => (vapidQ.isError ? describePush(vapidQ.error, "check whether notifications are set up") : null),
    [vapidQ.isError, vapidQ.error],
  );
  const subsError = useMemo(
    () => (subsQ.isError ? describePush(subsQ.error, "load your browsers") : null),
    [subsQ.isError, subsQ.error],
  );

  const patchMut = useMutation({
    mutationFn: async ({
      id,
      patch,
    }: {
      id: number;
      patch: { notify_on_signals?: boolean; notify_on_shared_scope?: boolean };
    }) => {
      await forgetPushRestore(client);
      return patchWebPushSubscription(client, id, patch);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: SUBS_QK }),
    onError: (e: unknown) => setActionNote(errorNote(e, "save that change")),
  });

  const deleteMut = useMutation({
    mutationFn: async (id: number) => {
      await forgetPushRestore(client);
      return deleteWebPushSubscription(client, id);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: SUBS_QK }),
    onError: (e: unknown) => setActionNote(errorNote(e, "remove that browser")),
  });

  const onEnableBrowserPush = useCallback(async () => {
    if (!supported || busy) return;
    setBusy(true);
    setActionNote(null);
    try {
      await forgetPushRestore(client);
      let vapidResp: Awaited<ReturnType<typeof getVapidPublicKey>>;
      try {
        vapidResp = await getVapidPublicKey(client);
      } catch (e) {
        if (e instanceof ApiError) {
          setActionNote(errorNote(e, "check whether notifications are set up"));
          return;
        }
        throw e;
      }

      const result = await Notification.requestPermission();
      setNotifPermission(result);
      if (result !== "granted") {
        // A refusal is explained by the standing "blocked" message below (notifPermission),
        // so only the dismissed-without-choosing case needs its own line.
        if (result !== "denied") setActionNote({ text: "Notifications were not allowed.", details: null });
        return;
      }

      const sub = await createBrowserPushSubscription(vapidResp.public_key);
      const j = sub.toJSON() as { endpoint?: string; keys?: { p256dh?: string; auth?: string } };
      const endpoint = j.endpoint;
      const k = j.keys;
      if (
        typeof endpoint !== "string" ||
        typeof k?.p256dh !== "string" ||
        typeof k?.auth !== "string"
      ) {
        throw new PushSubscribeError("Could not read subscription keys from this browser.");
      }

      await subscribeWebPush(client, {
        endpoint,
        keys: { p256dh: k.p256dh, auth: k.auth },
        user_agent: typeof navigator !== "undefined" ? navigator.userAgent?.slice(0, 256) : undefined,
      });
      await qc.invalidateQueries({ queryKey: SUBS_QK });
      setActionNote({ text: "This browser is registered for Web Push.", details: null });
    } catch (e: unknown) {
      setActionNote(errorNote(e, "turn on push in this browser"));
    } finally {
      setBusy(false);
    }
  }, [busy, client, qc, supported]);

  const title = "On this device";

  if (!authed) {
    return (
      <PageSection title={title}>
        <p className="m-0 text-sm text-muted-foreground">Sign in to turn on notifications in this browser.</p>
      </PageSection>
    );
  }

  if (!supported) {
    return (
      <PageSection title={title}>
        <p role="status" className="m-0 text-sm text-muted-foreground">
          This browser can't show notifications from Lumogis. Use a recent desktop or phone browser over a secure
          (https) connection, with notifications turned on.
        </p>
      </PageSection>
    );
  }

  const vapidUnavailable =
    vapidQ.isError && vapidQ.error instanceof ApiError && vapidQ.error.status === 503;

  const canEnable = !vapidUnavailable && !vapidQ.isPending && !!vapidQ.data && notifPermission !== "denied";

  const rows = subsQ.data?.subscriptions ?? [];
  const pending = patchMut.isPending || deleteMut.isPending;

  return (
    <PageSection
      title={title}
      description="Turn this on to get a notification in this browser when something needs you. Tapping one opens Lumogis on the right page; how it looks depends on your device."
    >
      {vapidQ.isPending ? (
        <p aria-busy="true" className="m-0 text-sm text-muted-foreground">
          Checking whether notifications are set up…
        </p>
      ) : vapidUnavailable ? (
        <p role="status" className="m-0 text-sm text-muted-foreground">
          Browser notifications are not set up on this Lumogis yet. Whoever runs Lumogis sets them up once, on its
          computer:{" "}
          <a
            href={PHONE_SETUP_DOC_URL}
            target="_blank"
            rel="noreferrer"
            className="text-accent-text underline underline-offset-2"
          >
            how to set them up
          </a>
          .
        </p>
      ) : vapidQ.isError ? (
        <ErrorAlert error={vapidError} />
      ) : null}

      {notifPermission === "denied" && !vapidUnavailable && !vapidQ.isPending && (
        <p role="status" className="m-0 text-sm">
          Notifications are blocked for this site in your browser settings. Allow them there, then reload this page.
        </p>
      )}

      {canEnable ? (
        <div className="mt-3">
          <Button type="button" onClick={() => void onEnableBrowserPush()} disabled={busy || pending}>
            {busy ? "Working…" : "Enable browser push on this device"}
          </Button>
        </div>
      ) : null}

      {actionNote ? (
        <div className="mt-3">
          <p role="status" className="m-0 text-sm">
            {actionNote.text}
          </p>
          <ErrorDetails details={actionNote.details} />
        </div>
      ) : null}

      {subsQ.isError ? (
        <ErrorAlert error={subsError} className="mt-3" />
      ) : subsQ.isPending && !vapidUnavailable ? (
        <p aria-busy="true" className="mt-3 mb-0 text-sm text-muted-foreground">
          Loading your browsers…
        </p>
      ) : subsQ.data ? (
        rows.length > 0 ? (
          <WebPushSubscriptionList
            rows={rows}
            onPatch={(id, patch) => patchMut.mutate({ id, patch })}
            onDelete={(id) => deleteMut.mutate(id)}
            pending={pending}
          />
        ) : (
          <p role="status" className="mt-3 mb-0 text-sm text-muted-foreground">
            No browser is signed up for notifications yet.
            {canEnable ? " Use the button above to allow them in this one." : null}
          </p>
        )
      ) : null}
    </PageSection>
  );
}

function WebPushSubscriptionList(props: {
  rows: WebPushSubscriptionRedacted[];
  onPatch: (id: number, patch: { notify_on_signals?: boolean; notify_on_shared_scope?: boolean }) => void;
  onDelete: (id: number) => void;
  pending: boolean;
}): JSX.Element {
  const { rows, onPatch, onDelete, pending } = props;
  const [removing, setRemoving] = useState<WebPushSubscriptionRedacted | null>(null);
  return (
    <div className="mt-4">
      <h3 className="m-0 text-sm font-semibold">Browsers signed up</h3>
      <ul role="list" className="m-0 mt-1 flex list-none flex-col divide-y divide-border p-0">
        {rows.map((row) => (
          <li key={row.id} role="group" aria-label={row.endpoint_origin} className="flex flex-col gap-2 py-3">
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <div className="text-sm font-medium break-words">{row.endpoint_origin}</div>
                <div className="text-xs text-muted-foreground">
                  Added {formatDateTime(row.created_at)}. Last used {formatDateTime(row.last_seen_at)}.
                </div>
                {row.last_error ? (
                  <div className="text-xs text-muted-foreground">Last problem: {row.last_error}</div>
                ) : null}
                {row.user_agent ? (
                  <div className="text-xs break-words text-muted-foreground">{row.user_agent}</div>
                ) : null}
              </div>
              <RowActions
                label={`Actions for ${row.endpoint_origin}`}
                items={[
                  { label: "Remove this browser", destructive: true, disabled: pending, onSelect: () => setRemoving(row) },
                ]}
              />
            </div>
            <div className="flex items-start gap-2">
              <Checkbox
                id={`push-signals-${row.id}`}
                checked={row.notify_on_signals}
                disabled={pending}
                onCheckedChange={(checked) => onPatch(row.id, { notify_on_signals: checked === true })}
              />
              <Label htmlFor={`push-signals-${row.id}`} className="font-normal">
                Tell me about emails that need me (the sender and subject are sent to this device)
              </Label>
            </div>
            <div className="flex items-start gap-2">
              <Checkbox
                id={`push-shared-${row.id}`}
                checked={row.notify_on_shared_scope}
                disabled={pending}
                onCheckedChange={(checked) => onPatch(row.id, { notify_on_shared_scope: checked === true })}
              />
              <Label htmlFor={`push-shared-${row.id}`} className="font-normal">
                Tell me when something is shared with the household
              </Label>
            </div>
          </li>
        ))}
      </ul>

      <AlertDialog open={removing !== null} onOpenChange={(open) => (open ? undefined : setRemoving(null))}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove this browser?</AlertDialogTitle>
            <AlertDialogDescription>
              {removing?.endpoint_origin} will stop getting notifications from Lumogis. You can turn them on again
              from that browser later.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructiveSolid"
              onClick={() => {
                if (removing) onDelete(removing.id);
                setRemoving(null);
              }}
            >
              Remove
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
