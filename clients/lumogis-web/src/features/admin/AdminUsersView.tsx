// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Members and invites. Rebuilt on the shared components in LUM-993 plan B Pass 6: the
// five hand-made modals are ui Dialog (forms) and AlertDialog (confirmations), members
// and invites are rows, and every API call, query key, invalidation and guard is as before.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { notifyDone, notifySaved } from "@/copy/feedback";
import { useAuth } from "../../auth/AuthProvider";
import type { McpTokenAdminRow } from "../../api/mcpTokens";
import {
  archivePathForInventoryEntry,
  downloadAdminUserExportZip,
  listUserImportArchives,
  postUserImport,
  type ArchiveInventoryEntry,
  type ImportPlan,
  type ImportReceipt,
} from "../../api/adminUserImports";
import { MIN_PASSWORD_LENGTH, adminSetUserPassword, type ErasureReceipt } from "../../api/passwordManagement";
import {
  absoluteInviteUrl,
  isLoopbackHost,
  listAdminInvites,
  mintAdminInvite,
  revokeAdminInvite,
  type InviteAdminRow,
} from "../../api/invites";
import { LazyPhoneQr } from "../../components/PhoneQrLazy";
import { EmptyState } from "../../components/page/EmptyState";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { RowActions, type RowAction } from "../../components/page/RowActions";
import { Alert, AlertDescription } from "../../components/ui/alert";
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
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../../components/ui/collapsible";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../components/ui/select";
import { Switch } from "../../components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { describeError, type DescribedError } from "../../copy/errors";
import { INSTALL_COPY } from "../../copy/install";
import { inviteQrUrl, isPinnedInviteLink } from "../../pwa/install/phoneAddress";
import { usePhoneAddress } from "../../pwa/install/usePhoneAddress";
import { formatDateTime } from "../../util/formatTimestamp";
import type { UserRow } from "../_shared/UserPicker";
import { downloadBlob } from "../../lib/downloadBlob";
import { adminResetConsequence, isBrowserKey, isDeviceKey, isPhoneKey } from "../me/mcpTokenDisplay";
import { formatLastActive, roleLabel } from "./adminUsersDisplay";

interface UserAdminView extends UserRow {
  created_at: string;
  last_login_at: string | null;
  last_seen_at: string | null; // LUM-334/520 — last authenticated request (throttled)
  display_name: string | null; // LUM-585 — admin-managed attribution label
}

type Role = "admin" | "user";

// What the confirm dialog is asking about. One AlertDialog serves every destructive or
// sweeping action on this page.
type Confirm =
  | { kind: "role"; user: UserAdminView; toAdmin: boolean }
  | { kind: "disable"; user: UserAdminView }
  | { kind: "delete"; user: UserAdminView }
  | { kind: "revokeInvite"; invite: InviteAdminRow };

/** A check this page makes itself before calling the server; its sentence is already plain. */
class FormMistake extends Error {
  readonly userMessage: string;
  constructor(userMessage: string) {
    super(userMessage);
    this.name = "FormMistake";
    this.userMessage = userMessage;
  }
}

function plainError(message: string): DescribedError {
  return { message, details: null, code: null, status: null };
}

function describeFormError(
  e: unknown,
  action: string,
  statuses?: Readonly<Partial<Record<number, string>>>,
): DescribedError {
  if (e instanceof FormMistake) return plainError(e.userMessage);
  return describeError(e, { action, statuses });
}

function safeExportedUserSummary(plan: ImportPlan): { email?: string; role?: string } {
  const u = plan.exported_user;
  if (!u || typeof u !== "object") return {};
  const o = u as Record<string, unknown>;
  return {
    email: typeof o.email === "string" ? o.email : undefined,
    role: typeof o.role === "string" ? o.role : undefined,
  };
}

/** "2 members · 1 admin" — singular/plural aware. */
function pluralCount(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

/** "Not imported: 3 items (signals 2, memories 1)." or null when nothing was left out. */
function notImportedLine(counts: Record<string, number> | undefined): string | null {
  const parts = Object.entries(counts ?? {}).filter(([, n]) => n > 0);
  if (parts.length === 0) return null;
  const total = parts.reduce((sum, [, n]) => sum + n, 0);
  const list = parts.map(([table, n]) => `${table.replace(/_/g, " ")} ${n}`).join(", ");
  return `Not imported: ${pluralCount(total, "item")} (${list}).`;
}

/** The import warnings an admin can act on, in plain words; any other code is shown as it is. */
function importWarningLine(warning: string): string {
  const [, code, count] = /^(memories_not_searchable|passages_not_imported|document_files_not_restored):(\d+)$/.exec(warning) ?? [];
  const n = Number(count);
  if (code === "memories_not_searchable") {
    return `${n} ${n === 1 ? "memory" : "memories"} can only be found by ${n === 1 ? "its" : "their"} exact words for now.`;
  }
  if (code === "passages_not_imported") {
    const them = n === 1 ? "it" : "them";
    return `${pluralCount(n, "piece")} of text from documents or chats ${n === 1 ? "was" : "were"} not saved, so search won't find ${them}. If it's many, delete this account and its shared items, then import the ZIP again.`;
  }
  if (code === "document_files_not_restored") {
    return `${pluralCount(n, "original file")} ${n === 1 ? "is" : "are"} in the ZIP but ${n === 1 ? "was" : "were"} not put back.`;
  }
  return warning;
}

const OWNS_WATCHED_FOLDERS =
  "This account owns the household's watched folders, so it can't be deleted yet. In the .env file on the computer that runs Lumogis, set INBOX_OWNER_USER_ID and INGEST_PATHS_OWNER_USER_ID to another member's user ID (Copy user ID, in the menu beside a member), then restart Lumogis. The value default means the first admin.";

const ROLE_LABELS: Record<Role, string> = { user: "Member", admin: "Admin" };

/** Member / Admin choice, shared by the create, invite and import dialogs. */
function RoleSelect({
  id,
  label,
  value,
  onChange,
}: {
  id: string;
  label: string;
  value: Role;
  onChange: (r: Role) => void;
}): JSX.Element {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select value={value} onValueChange={(v) => onChange(v === "admin" ? "admin" : "user")}>
        <SelectTrigger id={id} aria-label={label} className="w-48">
          <SelectValue>{(v: string | null) => ROLE_LABELS[v === "admin" ? "admin" : "user"]}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="user">Member</SelectItem>
          <SelectItem value="admin">Admin</SelectItem>
        </SelectContent>
      </Select>
    </div>
  );
}

/** Plain label for a backup file in the picker: whose it was, and anything wrong with it. */
function archiveLabel(a: ArchiveInventoryEntry): string {
  const who = a.exported_user_email ?? "Unknown member";
  const state = a.manifest_status === "valid" ? "" : " (needs checking)";
  return `${who} — ${a.archive_filename}${state}`;
}

export function AdminUsersView(): JSX.Element {
  const { client, user } = useAuth();
  const qc = useQueryClient();
  // Failures to read on the page itself; plain success is a toast. Failures inside a
  // dialog show in the dialog (`formErr`), where the person is looking.
  const [pageErr, setPageErr] = useState<DescribedError | null>(null);
  const [formErr, setFormErr] = useState<DescribedError | null>(null);
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [nEmail, setNEmail] = useState("");
  const [nPass, setNPass] = useState("");
  const [nRole, setNRole] = useState<Role>("user");
  const [resetFor, setResetFor] = useState<UserAdminView | null>(null);
  const [nameFor, setNameFor] = useState<UserAdminView | null>(null); // LUM-585
  const [nameInput, setNameInput] = useState("");
  const [resetPass, setResetPass] = useState("");
  const [resetConfirm, setResetConfirm] = useState("");

  const [importOpen, setImportOpen] = useState(false);
  const [importDryRun, setImportDryRun] = useState(true);
  const [importArchiveIdx, setImportArchiveIdx] = useState<number | null>(null);
  const [impEmail, setImpEmail] = useState("");
  const [impPass, setImpPass] = useState("");
  const [impRole, setImpRole] = useState<Role>("user");
  const [importDialogMsg, setImportDialogMsg] = useState<{ kind: "info"; text: string } | { kind: "error"; error: DescribedError } | null>(
    null,
  );
  const [lastPlan, setLastPlan] = useState<ImportPlan | null>(null);
  const [lastReceipt, setLastReceipt] = useState<ImportReceipt | null>(null);
  const [exportingId, setExportingId] = useState<string | null>(null);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteRole, setInviteRole] = useState<Role>("user");
  // LUM-577 — per-user shared-scope gate stamped on the invite. Admins always
  // see the shared household union regardless, so the choice only applies to members.
  const [inviteAllowsShared, setInviteAllowsShared] = useState(true);
  const [lastInviteUrl, setLastInviteUrl] = useState<string | null>(null);
  // LUM-988: Core's raw link (relative unless LUMOGIS_PUBLIC_ORIGIN is pinned) decides where a
  // phone may be sent; `lastInviteUrl` above is what the dialog shows. The QR is shown on request only.
  const [lastInviteCore, setLastInviteCore] = useState<string | null>(null);
  const [showInviteQr, setShowInviteQr] = useState(false);
  const phoneAddress = usePhoneAddress({ enabled: inviteOpen && lastInviteCore !== null });

  const listQ = useQuery({
    queryKey: ["admin", "users"],
    queryFn: () => client.getJson<UserAdminView[]>("/api/v1/admin/users"),
  });

  const archivesQ = useQuery({
    queryKey: ["admin", "user-imports"],
    queryFn: () => listUserImportArchives(client),
    enabled: importOpen,
  });

  const invitesQ = useQuery({
    queryKey: ["admin", "invites"],
    queryFn: () => listAdminInvites(client),
  });

  // LUM-885: resetting a password revokes the target's MCP tokens. Same key and URL as
  // AdminMcpTokensView (it lists revoked rows too), so count only the unrevoked ones.
  const resetTokensQ = useQuery({
    queryKey: ["mcp", "admin", resetFor?.id ?? ""],
    queryFn: () =>
      client.getJson<McpTokenAdminRow[]>(
        `/api/v1/admin/users/${encodeURIComponent(resetFor?.id ?? "")}/mcp-tokens`,
      ),
    enabled: Boolean(resetFor),
  });
  const resetActiveTokens = resetTokensQ.isSuccess
    ? resetTokensQ.data.filter((t) => t.revoked_at == null && !isDeviceKey(t)).length
    : null;
  const resetPhoneKeys = resetTokensQ.data?.filter((t) => t.revoked_at == null && isPhoneKey(t)).length ?? 0;
  const resetBrowserKeys = resetTokensQ.data?.filter((t) => t.revoked_at == null && isBrowserKey(t)).length ?? 0;

  const activeAdmins = useMemo(
    () => listQ.data?.filter((u) => u.role === "admin" && !u.disabled) ?? [],
    [listQ.data],
  );
  const isLastActiveAdmin = (u: UserAdminView) =>
    u.role === "admin" && !u.disabled && activeAdmins.length === 1 && activeAdmins[0]?.id === u.id;
  // The signed-in admin can't disable or delete their own account (backend returns 400 —
  // "ask another admin"); surface that as disabled controls instead of a raw error.
  const isSelf = (u: UserAdminView) => user != null && user.id === u.id;

  const memberSummary = useMemo(() => {
    const rows = listQ.data ?? [];
    const admins = rows.filter((u) => u.role === "admin").length;
    // Everything that isn't an admin counts as a member (the wire role `user`, surfaced
    // as "Member"); a future `guest` role would land here until it gets its own count.
    const members = rows.length - admins;
    return `${pluralCount(members, "member")} · ${pluralCount(admins, "admin")}`;
  }, [listQ.data]);

  const createM = useMutation({
    mutationFn: () =>
      client.postJson<{ email: string; password: string; role: Role }, UserAdminView>(
        "/api/v1/admin/users",
        { email: nEmail.trim(), password: nPass, role: nRole },
      ),
    onSuccess: () => {
      setCreateOpen(false);
      setNEmail("");
      setNPass("");
      setNRole("user");
      notifyDone("User created.");
      void qc.invalidateQueries({ queryKey: ["admin", "users"] });
    },
    onError: (e) => {
      setFormErr(describeFormError(e, "create the account", { 409: "Someone with that email already has an account." }));
    },
  });

  const patchM = useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body: { role?: Role; disabled?: boolean; display_name?: string | null };
    }) =>
      client.patchJson<typeof body, UserAdminView>(`/api/v1/admin/users/${encodeURIComponent(id)}`, body),
    onSuccess: (_data, vars) => {
      notifySaved();
      void qc.invalidateQueries({ queryKey: ["admin", "users"] });
      if (vars.body.role !== undefined) {
        // A demotion revokes the user's MCP tokens and cancels the invites they sent (LUM-885).
        void qc.invalidateQueries({ queryKey: ["mcp", "admin", vars.id] });
        void qc.invalidateQueries({ queryKey: ["admin", "invites"] });
      }
    },
    onError: (e) => {
      setPageErr(describeFormError(e, "save that change"));
    },
  });

  const resetPwM = useMutation({
    mutationFn: () => {
      if (!resetFor) throw new Error("no user");
      if (resetPass.length < MIN_PASSWORD_LENGTH) {
        throw new FormMistake(`Password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      }
      if (resetPass !== resetConfirm) {
        throw new FormMistake("Password and confirmation do not match.");
      }
      return adminSetUserPassword(client, resetFor.id, { newPassword: resetPass });
    },
    onSuccess: () => {
      if (resetFor) void qc.invalidateQueries({ queryKey: ["mcp", "admin", resetFor.id] });
      setResetFor(null);
      setResetPass("");
      setResetConfirm("");
      notifyDone("Password updated for user.");
      void qc.invalidateQueries({ queryKey: ["admin", "users"] });
    },
    onError: (e) => {
      setFormErr(describeFormError(e, "set the new password"));
    },
  });

  const delM = useMutation({
    mutationFn: (id: string) =>
      client.delete<{ receipt?: ErasureReceipt }>(`/api/v1/admin/users/${encodeURIComponent(id)}`),
    onSuccess: (data, id) => {
      notifyDone(
        data?.receipt?.status === "partial"
          ? "Member deleted. Part of their data could not be reached just now; Lumogis keeps trying."
          : "Member and their data deleted.",
      );
      void qc.invalidateQueries({ queryKey: ["admin", "shared-items"] });
      void qc.invalidateQueries({ queryKey: ["admin", "users"] });
      // Deleting revokes the user's MCP tokens and cancels the invites they sent (LUM-885).
      void qc.invalidateQueries({ queryKey: ["mcp", "admin", id] });
      void qc.invalidateQueries({ queryKey: ["admin", "invites"] });
    },
    onError: (e) => {
      setPageErr(describeFormError(e, "delete that member", { 409: OWNS_WATCHED_FOLDERS }));
      // The answer may have been lost after the deletion: show who is really still there.
      void qc.invalidateQueries({ queryKey: ["admin", "users"] });
    },
  });

  const inviteMintM = useMutation({
    // Admins always resolve to allows_shared=true server-side; send true for them
    // so the stored invite metadata matches the effective grant.
    mutationFn: () =>
      mintAdminInvite(client, {
        role: inviteRole,
        allows_shared: inviteRole === "admin" ? true : inviteAllowsShared,
      }),
    onSuccess: (res) => {
      setLastInviteUrl(absoluteInviteUrl(res.invite_url));
      setLastInviteCore(res.invite_url);
      setShowInviteQr(false);
      phoneAddress.setUsePlain(false);
      void qc.invalidateQueries({ queryKey: ["admin", "invites"] });
    },
    onError: (e) => {
      setFormErr(describeFormError(e, "create the invite"));
    },
  });

  const inviteRevokeM = useMutation({
    mutationFn: (id: string) => revokeAdminInvite(client, id),
    onSuccess: () => {
      notifyDone("Invite revoked.");
      void qc.invalidateQueries({ queryKey: ["admin", "invites"] });
    },
    onError: (e) => {
      setPageErr(describeFormError(e, "revoke the invite"));
    },
  });

  function inviteStatus(row: InviteAdminRow): string {
    if (row.used_at) return "Redeemed";
    if (row.revoked_at) return "Revoked";
    if (new Date(row.expires_at).getTime() <= Date.now()) return "Expired";
    return "Active";
  }

  async function copyInviteLink(): Promise<void> {
    const text = lastInviteUrl ?? "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setFormErr(null);
      notifyDone("Invite link copied to clipboard.");
    } catch {
      setFormErr(plainError("Could not copy automatically — select and copy the link below."));
    }
  }

  async function copyUserId(u: UserAdminView): Promise<void> {
    setPageErr(null);
    try {
      await navigator.clipboard.writeText(u.id);
      notifyDone(`User ID of ${u.email} copied.`);
    } catch {
      // Browsers allow copying only on https and localhost.
      setPageErr(plainError(`Could not copy automatically. The user ID of ${u.email} is ${u.id}`));
    }
  }

  function openInviteModal(): void {
    setInviteOpen(true);
    setInviteRole("user");
    setInviteAllowsShared(true);
    setLastInviteUrl(null);
    setLastInviteCore(null);
    setShowInviteQr(false);
    phoneAddress.setUsePlain(false);
    setFormErr(null);
  }

  function closeInviteModal(): void {
    setInviteOpen(false);
    setLastInviteCore(null);
    setShowInviteQr(false);
    phoneAddress.setUsePlain(false);
  }

  const importM = useMutation({
    mutationFn: async () => {
      const archives = archivesQ.data;
      if (importArchiveIdx === null || !archives || !archives[importArchiveIdx]) {
        throw new FormMistake("Select a backup archive.");
      }
      const entry = archives[importArchiveIdx] as ArchiveInventoryEntry;
      if (!impEmail.trim()) throw new FormMistake("Email is required.");
      if (impPass.length < MIN_PASSWORD_LENGTH) {
        throw new FormMistake(`New account password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      }
      const archive_path = archivePathForInventoryEntry(entry);
      return postUserImport(client, {
        archive_path,
        dry_run: importDryRun,
        new_user: { email: impEmail.trim(), password: impPass, role: impRole },
      });
    },
    onSuccess: (result) => {
      setImportDialogMsg(null);
      if (result.kind === "plan") {
        setLastPlan(result.plan);
        setLastReceipt(null);
        setImportDialogMsg({
          kind: "info",
          text: result.plan.would_succeed
            ? "Preview: import would succeed. Uncheck “Preview only” to create the account."
            : "Preview: import would be refused — see details below.",
        });
        return;
      }
      setLastPlan(null);
      setLastReceipt(result.receipt);
      setImpPass("");
      setImportDialogMsg({
        kind: "info",
        text: "Import complete. The new account is ready. Its first password was set from this form only and is not shown again.",
      });
      void qc.invalidateQueries({ queryKey: ["admin", "users"] });
      void qc.invalidateQueries({ queryKey: ["admin", "user-imports"] });
    },
    onError: (e) => {
      setImportDialogMsg({ kind: "error", error: describeFormError(e, "import the backup") });
    },
  });

  async function runExportBackup(u: UserAdminView): Promise<void> {
    setExportingId(u.id);
    setPageErr(null);
    try {
      const { blob, filename } = await downloadAdminUserExportZip(client, u.id);
      downloadBlob(blob, filename);
      notifyDone(`Download started for ${u.email}.`);
    } catch (e) {
      setPageErr(describeFormError(e, "export the backup"));
    } finally {
      setExportingId(null);
    }
  }

  function openImportModal(): void {
    setImportOpen(true);
    setImportDryRun(true);
    setImportArchiveIdx(null);
    setImpEmail("");
    setImpPass("");
    setImpRole("user");
    setImportDialogMsg(null);
    setLastPlan(null);
    setLastReceipt(null);
  }

  function openCreateModal(): void {
    setFormErr(null);
    setCreateOpen(true);
  }

  function closeReset(): void {
    setResetFor(null);
    setResetPass("");
    setResetConfirm("");
    setFormErr(null);
  }

  if (listQ.isPending) {
    return (
      <LoadingPlaceholder label="Loading members…">
        <SkeletonText lines={4} />
      </LoadingPlaceholder>
    );
  }
  if (listQ.isError) {
    return <ErrorState message="Lumogis couldn't load your members." onRetry={() => void listQ.refetch()} />;
  }

  const members = listQ.data ?? [];

  // The confirm dialog's words and action, by kind. The dialog is a confirmation, not the
  // guard: the server still refuses the last admin and self changes.
  const confirmCopy = (() => {
    if (!confirm) return null;
    // Demoting, turning off or deleting an admin ends the speaker tokens they made (LUM-1149).
    const speakers =
      confirm.kind !== "revokeInvite" && confirm.user.role === "admin"
        ? " If they made a speaker token, those speakers stop answering until you make a new one."
        : "";
    if (confirm.kind === "role") {
      const email = confirm.user.email;
      return confirm.toAdmin
        ? {
            title: `Make ${email} an Admin?`,
            body: "Admins can manage every household member, including other admins.",
            action: "Make Admin",
            destructive: false,
            run: () => patchM.mutate({ id: confirm.user.id, body: { role: "admin" } }),
          }
        : {
            title: `Change ${email} to Member?`,
            body: "They will lose admin access to household management. They will be signed out on every device, their keys for connected AI apps revoked and any invites they sent cancelled." + speakers,
            action: "Make Member",
            destructive: true,
            run: () => patchM.mutate({ id: confirm.user.id, body: { role: "user" } }),
          };
    }
    if (confirm.kind === "disable") {
      return {
        title: `Turn off ${confirm.user.email}?`,
        body: "They will not be able to use Lumogis until you turn their account back on." + speakers,
        action: "Turn off",
        destructive: true,
        run: () => patchM.mutate({ id: confirm.user.id, body: { disabled: true } }),
      };
    }
    if (confirm.kind === "delete") {
      return {
        title: `Delete ${confirm.user.email}?`,
        body: "Their account and everything Lumogis holds for them is deleted: documents, chats, notes, mail, entries and connections. They are signed out on every device, their keys for connected AI apps revoked and any invites they sent cancelled. This cannot be undone, so offer them a download first (Export backup). What they shared with the household stays, without their name; you can delete it under Settings → Shared with the household. Facts about them are deleted, shared ones too." + speakers,
        action: "Delete",
        destructive: true,
        run: () => delM.mutate(confirm.user.id),
      };
    }
    return {
      title: "Revoke this invite?",
      body: "The link stops working before it is used. You can make a new invite later.",
      action: "Revoke",
      destructive: true,
      run: () => inviteRevokeM.mutate(confirm.invite.id),
    };
  })();

  const memberActions = (u: UserAdminView): RowAction[] => {
    const lastAdmin = isLastActiveAdmin(u);
    const self = isSelf(u);
    const willPromoteToAdmin = u.role !== "admin";
    return [
      {
        label: "Set name",
        onSelect: () => {
          setPageErr(null);
          setNameInput(u.display_name ?? "");
          setNameFor(u);
        },
      },
      {
        // Single source of truth for the role toggle so the label and the PATCH body can
        // never drift apart (`toAdmin` drives both).
        label: `Make ${willPromoteToAdmin ? "Admin" : "Member"}`,
        disabled: lastAdmin,
        onSelect: () => {
          setPageErr(null);
          setConfirm({ kind: "role", user: u, toAdmin: willPromoteToAdmin });
        },
      },
      {
        label: "Reset password",
        onSelect: () => {
          setPageErr(null);
          setFormErr(null);
          setResetPass("");
          setResetConfirm("");
          setResetFor(u);
        },
      },
      {
        label: exportingId === u.id ? "Exporting…" : "Export backup",
        disabled: exportingId === u.id,
        onSelect: () => void runExportBackup(u),
      },
      { label: "Copy user ID", onSelect: () => void copyUserId(u) },
      {
        label: u.disabled ? "Turn on" : "Turn off",
        destructive: !u.disabled,
        // Turning someone back on must stay possible: the old page disabled this
        // control for every turned-off member, so nobody could be re-enabled
        // from the UI (found in LUM-993 plan B Pass 6). Turning on needs no confirm.
        disabled: lastAdmin || self,
        onSelect: () => {
          setPageErr(null);
          if (u.disabled) patchM.mutate({ id: u.id, body: { disabled: false } });
          else setConfirm({ kind: "disable", user: u });
        },
      },
      {
        label: "Delete",
        destructive: true,
        disabled: lastAdmin || self,
        onSelect: () => {
          setPageErr(null);
          setConfirm({ kind: "delete", user: u });
        },
      },
    ];
  };

  /** Why some actions are greyed out. Priority mirrors the backend check order (the
   * last-admin guard is evaluated before the self guard in admin_users.py), so the note
   * stays consistent with the error the API would return if the action went through. */
  function guardNote(u: UserAdminView): string | null {
    if (isLastActiveAdmin(u)) return "The only active admin, so this account can't be changed, turned off or deleted.";
    if (isSelf(u)) return "This is you. Another admin can turn your account off. To delete it, go to Settings → Profile.";
    return null;
  }

  const invites = invitesQ.data ?? [];
  // LUM-988: the QR's link (one rule, inviteQrUrl) and whether the secure/plain switch applies.
  const qrLink =
    lastInviteCore !== null && phoneAddress.status === "ready"
      ? inviteQrUrl(lastInviteCore, phoneAddress.address, phoneAddress.usePlain)
      : null;
  // A secure-address QR always has a way out (R9): the line, and the switch when a plain address that
  // did not come from this device's typed field is known. A pinned origin's link is never rebased.
  const inviteQrViaSecure =
    lastInviteCore !== null && phoneAddress.address.secureAddress !== null && !isPinnedInviteLink(lastInviteCore);
  const inviteQrSwitchable =
    inviteQrViaSecure &&
    lastInviteCore !== null &&
    lastInviteCore.startsWith("/") &&
    phoneAddress.address.plainAlternative !== null &&
    phoneAddress.address.plainAlternativeSource !== "stored";

  const submitCreate = (e: FormEvent) => {
    e.preventDefault();
    setPageErr(null);
    setFormErr(null);
    createM.mutate();
  };

  return (
    <div className="flex flex-col gap-2">
      <ErrorAlert error={pageErr} />

      <PageSection
        title="Members"
        description="Everyone who can sign in to this Lumogis. Create an account and share the first password yourself, or send a single-use invite link (valid for 48 hours) so they can sign up on their own."
      >
        <div className="flex flex-col gap-4">
          <p className="m-0 text-sm text-muted-foreground" data-testid="member-summary">
            {memberSummary}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" onClick={openCreateModal}>
              Create user
            </Button>
            <Button type="button" variant="outline" onClick={openInviteModal}>
              Invite member
            </Button>
            <Button type="button" variant="outline" onClick={openImportModal}>
              Import from backup
            </Button>
          </div>
          <div data-testid="admin-users-table-scroll">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Member</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead className="w-12 text-right">
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {members.map((u) => {
                  const note = guardNote(u);
                  return (
                    <TableRow key={u.id}>
                      <TableCell className="min-w-0 whitespace-normal">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium break-all">{u.email}</span>
                          {u.disabled ? <Badge variant="outline">Turned off</Badge> : null}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {u.display_name ? (
                            <span data-testid={`display-name-${u.id}`}>{u.display_name} · </span>
                          ) : null}
                          {u.last_seen_at
                            ? `Last active ${formatLastActive(u.last_seen_at)}`
                            : "No activity yet"}
                        </div>
                        {note ? <div className="text-xs text-muted-foreground">{note}</div> : null}
                      </TableCell>
                      <TableCell>
                        <Badge variant={u.role === "admin" ? "default" : "secondary"}>{roleLabel(u.role)}</Badge>
                      </TableCell>
                      <TableCell className="text-right">
                        <RowActions label={`More actions for ${u.email}`} items={memberActions(u)} />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        </div>
      </PageSection>

      <PageSection title="Invites" description="Links you have made for people to join. Each works once.">
        {invitesQ.isPending ? (
          <LoadingPlaceholder label="Loading invites…">
            <SkeletonText lines={2} />
          </LoadingPlaceholder>
        ) : invitesQ.isError ? (
          <ErrorState message="Lumogis couldn't load the invites." onRetry={() => void invitesQ.refetch()} />
        ) : invites.length === 0 ? (
          <EmptyState
            title="No invites yet"
            helperText="Invite someone to give them their own account."
            actions={[{ label: "Invite someone", onClick: openInviteModal, primary: true }]}
          />
        ) : (
          <>
            <ul role="list" className="m-0 flex list-none flex-col divide-y divide-border p-0">
              {invites.map((inv) => {
                const status = inviteStatus(inv);
                return (
                  <li key={inv.id} className="flex min-h-12 flex-wrap items-center gap-2 py-1.5">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                        {roleLabel(inv.role)} invite
                        <Badge variant={status === "Active" ? "default" : "secondary"}>{status}</Badge>
                      </div>
                      <div className="text-xs text-muted-foreground">
                        {status === "Active" ? "Expires" : "Was due to expire"} {formatDateTime(inv.expires_at)}.{" "}
                        Can see Family: {inv.role === "admin" || inv.allows_shared ? "yes" : "no"}.
                      </div>
                    </div>
                    {status === "Active" ? (
                      <RowActions
                        label={`Actions for ${roleLabel(inv.role)} invite expiring ${formatDateTime(inv.expires_at)}`}
                        items={[
                          {
                            label: "Revoke",
                            destructive: true,
                            disabled: inviteRevokeM.isPending,
                            onSelect: () => setConfirm({ kind: "revokeInvite", invite: inv }),
                          },
                        ]}
                      />
                    ) : null}
                  </li>
                );
              })}
            </ul>
            <Collapsible className="mt-2">
              <CollapsibleTrigger
                render={<Button type="button" variant="ghost" size="sm" className="-ml-2 group/trigger" />}
              >
                <ChevronDown
                  aria-hidden="true"
                  className="transition-transform group-aria-expanded/trigger:rotate-180"
                />
                Details
              </CollapsibleTrigger>
              <CollapsibleContent className="pt-2 text-sm">
                <p className="m-0 mb-1 text-muted-foreground">
                  The first characters of each invite link, to tell invites apart.
                </p>
                <ul role="list" className="m-0 list-none p-0">
                  {invites.map((inv) => (
                    <li key={inv.id}>
                      {inviteStatus(inv)}: <code>{inv.token_prefix ?? "—"}</code>
                    </li>
                  ))}
                </ul>
              </CollapsibleContent>
            </Collapsible>
          </>
        )}
      </PageSection>

      {/* Create user */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <form className="grid gap-4" onSubmit={submitCreate}>
            <DialogHeader>
              <DialogTitle>New user</DialogTitle>
              <DialogDescription>
                You choose the first password and share it with them yourself.
              </DialogDescription>
            </DialogHeader>
            <ErrorAlert error={formErr} />
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="new-user-email">Email</Label>
              <Input
                id="new-user-email"
                type="email"
                required
                value={nEmail}
                onChange={(e) => setNEmail(e.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="new-user-password">Password (at least 12 characters)</Label>
              <Input
                id="new-user-password"
                type="password"
                required
                minLength={12}
                value={nPass}
                onChange={(e) => setNPass(e.target.value)}
                autoComplete="new-password"
              />
            </div>
            <RoleSelect id="new-user-role" label="Role" value={nRole} onChange={setNRole} />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={createM.isPending}>
                Create
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Reset password. A form, so a Dialog; the consequence is stated in it. */}
      <Dialog open={resetFor !== null} onOpenChange={(open) => (open ? undefined : closeReset())}>
        <DialogContent>
          <form
            className="grid gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              setPageErr(null);
              setFormErr(null);
              resetPwM.mutate();
            }}
          >
            <DialogHeader>
              <DialogTitle>Reset password — {resetFor?.email}</DialogTitle>
              <DialogDescription data-testid="admin-reset-consequence">
                {resetFor ? adminResetConsequence(resetFor.email, resetActiveTokens, resetPhoneKeys, resetBrowserKeys) : null}
              </DialogDescription>
            </DialogHeader>
            <ErrorAlert error={formErr} />
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="reset-password">New password (at least {MIN_PASSWORD_LENGTH} characters)</Label>
              <Input
                id="reset-password"
                type="password"
                required
                minLength={MIN_PASSWORD_LENGTH}
                value={resetPass}
                onChange={(e) => setResetPass(e.target.value)}
                autoComplete="new-password"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="reset-password-confirm">Confirm password</Label>
              <Input
                id="reset-password-confirm"
                type="password"
                required
                minLength={MIN_PASSWORD_LENGTH}
                value={resetConfirm}
                onChange={(e) => setResetConfirm(e.target.value)}
                autoComplete="new-password"
              />
            </div>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={closeReset}>
                Cancel
              </Button>
              <Button type="submit" disabled={resetPwM.isPending}>
                Save
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Display name (LUM-585) */}
      <Dialog open={nameFor !== null} onOpenChange={(open) => (open ? undefined : setNameFor(null))}>
        <DialogContent>
          <form
            className="grid gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!nameFor) return;
              setPageErr(null);
              // Empty clears the name (→ NULL → email local-part attribution).
              patchM.mutate({ id: nameFor.id, body: { display_name: nameInput } });
              setNameFor(null);
            }}
          >
            <DialogHeader>
              <DialogTitle>Display name — {nameFor?.email}</DialogTitle>
              <DialogDescription>
                Shown as &ldquo;Shared by …&rdquo; on this member&apos;s shared items. Leave empty to use their email
                name.
              </DialogDescription>
            </DialogHeader>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="display-name">Display name</Label>
              <Input
                id="display-name"
                type="text"
                maxLength={64}
                data-testid="display-name-input"
                value={nameInput}
                onChange={(e) => setNameInput(e.target.value)}
              />
            </div>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setNameFor(null)}>
                Cancel
              </Button>
              <Button type="submit">Save</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Invite member */}
      <Dialog open={inviteOpen} onOpenChange={(next) => (next ? setInviteOpen(true) : closeInviteModal())}>
        <DialogContent>
          <div className="grid gap-4">
            <DialogHeader>
              <DialogTitle>Invite member</DialogTitle>
              <DialogDescription>
                Makes a single-use link valid for 48 hours. Copy it and share it securely. The link is shown only once.
              </DialogDescription>
            </DialogHeader>
            <ErrorAlert error={formErr} />
            <RoleSelect id="invite-role" label="Role for new member" value={inviteRole} onChange={setInviteRole} />
            <div className="flex flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <Checkbox
                  id="invite-allows-shared"
                  checked={inviteRole === "admin" ? true : inviteAllowsShared}
                  disabled={inviteRole === "admin"}
                  onCheckedChange={(c) => setInviteAllowsShared(c === true)}
                />
                <Label htmlFor="invite-allows-shared" className="font-normal">
                  Can see Family
                </Label>
              </div>
              <p className="m-0 text-xs text-muted-foreground">
                {inviteRole === "admin"
                  ? "Admins always see Family."
                  : "Family is what people here share: documents, chats, notes and the family folder. Without this, this member sees only their own things."}
              </p>
            </div>
            {lastInviteUrl ? (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="invite-link">Invite link</Label>
                <Input id="invite-link" readOnly value={lastInviteUrl} />
                {isLoopbackHost(window.location.hostname) ? (
                  <p className="m-0 text-xs text-muted-foreground">
                    This link only works on this computer. Open Lumogis at its network address to invite others.
                  </p>
                ) : null}
                {qrLink ? (
                  <div className="flex flex-col gap-2 pt-1">
                    <div>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        aria-expanded={showInviteQr}
                        onClick={() => setShowInviteQr((v) => !v)}
                      >
                        {showInviteQr ? INSTALL_COPY.inviteHideQr : INSTALL_COPY.inviteShowQr}
                      </Button>
                    </div>
                    {showInviteQr ? (
                      <>
                        <LazyPhoneQr
                          url={qrLink}
                          minSize={256}
                          label={INSTALL_COPY.inviteQrLabel}
                          showUrl={false}
                        />
                        <p className="m-0 text-sm text-muted-foreground">
                          {INSTALL_COPY.inviteCaption(new URL(qrLink).origin)}
                        </p>
                        {inviteQrViaSecure ? (
                          <div className="flex flex-col gap-2">
                            <p className="m-0 text-sm text-muted-foreground">{INSTALL_COPY.secureFallback}</p>
                            {inviteQrSwitchable ? (
                              <div className="flex items-center gap-3">
                                <Switch
                                  id="invite-qr-use-plain"
                                  checked={phoneAddress.usePlain}
                                  onCheckedChange={(c) => phoneAddress.setUsePlain(c)}
                                />
                                <Label htmlFor="invite-qr-use-plain" className="font-normal">
                                  {INSTALL_COPY.usePlainSwitch}
                                </Label>
                              </div>
                            ) : null}
                          </div>
                        ) : null}
                      </>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : null}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={closeInviteModal}>
                Close
              </Button>
              {lastInviteUrl ? (
                <Button type="button" variant="secondary" onClick={() => void copyInviteLink()}>
                  Copy link
                </Button>
              ) : null}
              <Button
                type="button"
                disabled={inviteMintM.isPending}
                onClick={() => {
                  setFormErr(null);
                  inviteMintM.mutate();
                }}
              >
                {lastInviteUrl ? "Generate another link" : "Generate invite link"}
              </Button>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>

      {/* Import from backup */}
      <Dialog open={importOpen} onOpenChange={setImportOpen}>
        <DialogContent className="max-h-[calc(var(--lumogis-app-h,100dvh)-2rem)] overflow-y-auto sm:max-w-xl">
          <div className="grid gap-4">
            <DialogHeader>
              <DialogTitle>Import from backup</DialogTitle>
              <DialogDescription>
                Restores a backup file that is already stored on the server. It does not upload a file from your
                computer. The new account&apos;s first password is only sent with this request and is not kept in the
                backup.
              </DialogDescription>
            </DialogHeader>
            {importDialogMsg?.kind === "error" ? <ErrorAlert error={importDialogMsg.error} /> : null}
            {importDialogMsg?.kind === "info" ? (
              <Alert role="status">
                <AlertDescription>{importDialogMsg.text}</AlertDescription>
              </Alert>
            ) : null}
            {archivesQ.isPending && <p className="m-0 text-sm text-muted-foreground">Loading backups…</p>}
            {archivesQ.isError && (
              <Alert variant="destructive">
                <AlertDescription>Could not load the list of backups.</AlertDescription>
              </Alert>
            )}
            {archivesQ.isSuccess && archivesQ.data.length === 0 && (
              <p className="m-0 text-sm">
                No backups found on the server. Use “Export backup” in a member&apos;s “…” menu first.
              </p>
            )}
            {archivesQ.isSuccess && archivesQ.data.length > 0 && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="import-archive">Backup archive</Label>
                <Select
                  value={importArchiveIdx === null ? null : String(importArchiveIdx)}
                  onValueChange={(v) => {
                    setImportArchiveIdx(v == null || v === "" ? null : Number(v));
                    setLastPlan(null);
                    setLastReceipt(null);
                  }}
                >
                  <SelectTrigger id="import-archive" aria-label="Backup archive" className="w-full">
                    <SelectValue>
                      {(v: string | null) => {
                        const a = v == null ? undefined : archivesQ.data[Number(v)];
                        return a ? archiveLabel(a) : "Choose a backup";
                      }}
                    </SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {archivesQ.data.map((a, i) => (
                      <SelectItem key={`${a.user_id}/${a.archive_filename}`} value={String(i)}>
                        {archiveLabel(a)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-email">New account email</Label>
              <Input
                id="import-email"
                type="email"
                required
                value={impEmail}
                onChange={(e) => setImpEmail(e.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-password">New account password (at least {MIN_PASSWORD_LENGTH} characters)</Label>
              <Input
                id="import-password"
                type="password"
                required
                minLength={MIN_PASSWORD_LENGTH}
                value={impPass}
                onChange={(e) => setImpPass(e.target.value)}
                autoComplete="new-password"
              />
            </div>
            <RoleSelect id="import-role" label="Role" value={impRole} onChange={setImpRole} />
            <div className="flex items-center gap-2">
              <Checkbox
                id="import-dry-run"
                checked={importDryRun}
                onCheckedChange={(c) => {
                  setImportDryRun(c === true);
                  setLastPlan(null);
                  setLastReceipt(null);
                }}
              />
              <Label htmlFor="import-dry-run" className="font-normal">
                Preview only (no account is created)
              </Label>
            </div>
            {lastPlan && (
              <div role="region" aria-label="Import preview" className="flex flex-col gap-1 text-sm">
                <p className="m-0">
                  <strong>{lastPlan.would_succeed ? "The import would work." : "The import would be refused."}</strong>
                </p>
                {(() => {
                  const su = safeExportedUserSummary(lastPlan);
                  if (su.email || su.role) {
                    return (
                      <p className="m-0">
                        Backed up from{" "}
                        {[su.email, su.role ? roleLabel(su.role) : undefined].filter(Boolean).join(" · ")}.
                      </p>
                    );
                  }
                  return null;
                })()}
                {lastPlan.warnings.length > 0 && (
                  <div>
                    <strong>Warnings</strong>
                    <ul className="m-0 pl-5">
                      {lastPlan.warnings.map((w) => (
                        <li key={w}>{w}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {lastPlan.missing_sections.length > 0 && (
                  <p className="m-0">Missing from the backup: {lastPlan.missing_sections.join(", ")}.</p>
                )}
              </div>
            )}
            {lastReceipt && (
              <div role="region" aria-label="Import result" className="flex flex-col gap-1 text-sm">
                <p className="m-0">Parts imported: {lastReceipt.sections_imported.length}.</p>
                {notImportedLine(lastReceipt.leaf_pk_collisions_per_table) && (
                  <p className="m-0">{notImportedLine(lastReceipt.leaf_pk_collisions_per_table)}</p>
                )}
                {(lastReceipt.warnings?.length ?? 0) > 0 && (
                  <div>
                    <strong>Warnings</strong>
                    <ul className="m-0 pl-5">
                      {lastReceipt.warnings!.map((w) => (
                        <li key={w}>{importWarningLine(w)}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setImportOpen(false)}>
                Close
              </Button>
              <Button
                type="button"
                disabled={importM.isPending || !archivesQ.data?.length}
                onClick={() => {
                  setImportDialogMsg(null);
                  importM.mutate();
                }}
              >
                {importDryRun ? "Run preview" : "Run import"}
              </Button>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>

      {/* Confirmations: change role, turn off, delete, revoke an invite. */}
      <AlertDialog open={confirm !== null} onOpenChange={(open) => (open ? undefined : setConfirm(null))}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{confirmCopy?.title}</AlertDialogTitle>
            <AlertDialogDescription>{confirmCopy?.body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant={confirmCopy?.destructive ? "destructiveSolid" : "default"}
              onClick={() => {
                confirmCopy?.run();
                setConfirm(null);
              }}
            >
              {confirmCopy?.action}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
