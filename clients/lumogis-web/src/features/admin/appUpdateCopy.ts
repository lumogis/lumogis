// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every sentence the in-app update panel shows (LUM-1088), keyed by the server's
// refusal / run / error code, in one place so the vocabulary test and a reviewer read
// them together. The server decides; this file only words the answer.

import type {
  AppUpdateErrorBody,
  AppUpdatePhase,
  AppUpdateRefusal,
  AppUpdateRun,
} from "../../api/adminAppUpdate";
import { docUrl } from "../../copy/docLinks";

export const UPDATE_DOC_URL = docUrl("docs/deployment/upgrading.md", "update-from-settings");
export const UNFINISHED_DOC_URL = docUrl("docs/deployment/upgrading.md", "if-the-update-did-not-finish");
export const PAGE_GONE_DOC_URL = docUrl("docs/deployment/upgrading.md", "if-the-page-does-not-come-back");
export const GOING_BACK_DOC_URL = docUrl("docs/deployment/upgrading.md", "going-back");
export const COMPOSE_CHANGED_DOC_URL = docUrl("docs/deployment/upgrading.md", "when-the-compose-file-changed");

export interface CopyLink {
  label: string;
  href: string;
}

export interface UpdateMessage {
  /** One plain sentence. */
  text: string;
  /** Extra lines (steps, ids). */
  lines?: string[];
  link?: CopyLink;
}

const BY_HAND: CopyLink = { label: "How to update by hand", href: UPDATE_DOC_URL };

/** Copy for a refusal the server gave in `GET /api/v1/admin/update`. */
export function refusalCopy(refusal: AppUpdateRefusal): UpdateMessage {
  switch (refusal.code) {
    case "checkout":
      return { text: "This Lumogis runs from a source checkout. On the server, run git pull && make update." };
    case "install_unknown":
      return { text: "Lumogis can't tell how it was installed, so it can't update itself. Update on the server by hand.", link: BY_HAND };
    case "auth_off":
      return { text: "Sign-in is off, so Lumogis won't update itself. Update on the server by hand.", link: BY_HAND };
    case "version_pinned":
      return {
        text: "This install is fixed to one version. To update from here, set LUMOGIS_VERSION=release in the .env file and start Lumogis again, or update by hand.",
        link: BY_HAND,
      };
    case "image_pinned":
      return {
        text: "A docker-compose.override.yml (or another compose file) fixes the version of a Lumogis part. Remove those image: lines to update from here, or update by hand.",
        link: BY_HAND,
      };
    case "backups_off":
      return { text: "Backups are turned off. Lumogis takes a backup before it updates, so turn them on first (BACKUP_ENABLED in the .env file)." };
    case "no_stack_control":
      return { text: "Lumogis can't reach its helper service. Run docker compose up -d on the server, or update by hand.", link: BY_HAND };
    case "no_manifest":
      return { text: "This release can't be installed from here. Update by hand.", link: BY_HAND };
    case "manifest_unavailable":
    case "manifest_invalid":
      return { text: "Couldn't check whether this release can be installed from here. Try again later." };
    case "manual_steps":
      return { text: "This release needs these steps by hand first:" };
    case "too_old":
      return {
        text: refusal.min_version
          ? `This release can't be reached in one step. Update to ${refusal.min_version} first.`
          : "This release can't be reached in one step. Update to an earlier release first.",
      };
    case "compose_changed":
      return {
        text: "This release changes the docker-compose.yml file. Download the new file from the release, then run docker compose up -d.",
        link: { label: "Steps for a changed compose file", href: COMPOSE_CHANGED_DOC_URL },
      };
    case "graph_busy":
      return { text: "The knowledge graph is being turned on or off. Try again once it has finished." };
    case "part_busy":
      return { text: "Another part of Lumogis is being turned on or off. Try again once it has finished." };
    case "in_progress":
      return { text: "An update is already running." };
    case "previous_run_unresolved":
      return {
        text: "The last update did not finish. Follow the steps for that first; the update button comes back afterwards.",
        link: { label: "If the update did not finish", href: UNFINISHED_DOC_URL },
      };
  }
}

/** Copy for a failed POST (409 refusal, 409 target_changed, 502, 503). */
export function startErrorCopy(body: AppUpdateErrorBody): UpdateMessage {
  switch (body.code) {
    case "target_changed":
      return {
        text: body.latest_version
          ? `A newer release came out (${body.latest_version}). Read its notes, then try again.`
          : "A newer release came out. Read its notes, then try again.",
      };
    case "launch_failed":
      if (body.detail_code === "stack_control_outdated") {
        return { text: "The helper service is older than Lumogis itself. Run docker compose up -d on the server, then try again." };
      }
      return { text: "Lumogis couldn't start the update. Nothing changed." };
    case "no_stack_control":
      return refusalCopy({ code: "no_stack_control" });
    default:
      return refusalCopy({ code: body.code });
  }
}

export const CONFIRM_TITLE = "Update Lumogis now?";

export function confirmText(target: string, current: string): string {
  return `Lumogis downloads ${target}, takes a backup, and restarts. It is unavailable for a few minutes. If ${target} does not start, Lumogis goes back to ${current}; anything saved while it updates may be lost.`;
}

export const RECONNECTING = "Lumogis is restarting… reconnecting.";
export const LOST_TOUCH =
  "Lost touch with Lumogis. Reload this page; if it does not come back, follow the steps for when the page does not come back.";
export const LOST_LINK: CopyLink = { label: "If the page does not come back", href: PAGE_GONE_DOC_URL };

export function stillStarting(minutes: number): string {
  return `Still starting… Lumogis waits up to ${minutes} minute${minutes === 1 ? "" : "s"} for the new version before going back.`;
}

export interface ProgressStep {
  id: AppUpdatePhase;
  label: string;
}

export const PROGRESS_STEPS: readonly ProgressStep[] = [
  { id: "downloading", label: "Downloading" },
  { id: "backing_up", label: "Backing up" },
  { id: "restarting", label: "Restarting" },
  { id: "checking", label: "Checking" },
];

export function phaseLabel(phase: AppUpdatePhase): string {
  switch (phase) {
    case "starting":
    case "preflight":
      return "Getting ready";
    case "downloading":
      return "Downloading";
    case "backing_up":
      return "Backing up";
    case "restarting":
      return "Restarting";
    case "checking":
      return "Checking";
    case "rolling_back":
      return "Going back";
    case "done":
      return "Done";
  }
}

/** `20261216-214500` → `2026-12-16 21:45`; anything else is shown as given. */
export function snapshotLabel(id: string): string {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})\d{2}$/.exec(id);
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}` : id;
}

export type OutcomeTone = "success" | "neutral" | "warning" | "danger";

export interface RunOutcome {
  tone: OutcomeTone;
  title: string;
  lines: string[];
  link?: CopyLink;
  /** Show the Reload button (a new Web bundle is waiting). */
  reload?: boolean;
  /** The household must act: the panel keeps showing this until a newer run starts. */
  needsAction?: boolean;
}

const DO_NOT_RESTART = "Lumogis is still running the old version, but do not restart it until you have followed the steps below.";

function snapshotLines(run: AppUpdateRun): string[] {
  const out: string[] = [];
  if (run.snapshot_id) out.push(`Backup taken before the update: ${run.snapshot_id}`);
  if (run.safety_snapshot_id) out.push(`Backup of your data at the moment of going back: ${run.safety_snapshot_id}`);
  if (run.log_file) out.push(`Log file in the install folder: .lumogis-state/${run.log_file}`);
  return out;
}

const REASON: Partial<Record<NonNullable<AppUpdateRun["code"]>, string>> = {
  preflight_failed: "Lumogis couldn't get ready (it could not read its own database).",
  compose_invalid: "The compose files have a mistake.",
  capture_failed: "Lumogis couldn't record the running version first. See the steps for an update that did not finish.",
  pull_failed: "The download failed (a full disk or no connection).",
  version_mismatch: "A newer release is being published. Try again in an hour.",
  compose_mismatch: "This release changes the docker-compose.yml file. Download the new file from the release first.",
  backup_failed: "The backup failed.",
  backup_skipped: "The backup was skipped (are backups switched on?).",
  backup_partial: "The backup saved only part of your data.",
  launch_failed: "Lumogis couldn't start the update.",
  no_stack_control: "Lumogis couldn't reach its helper service.",
};

/** What a run in `run` means for the household. Null while it is simply running. */
export function runOutcome(run: AppUpdateRun): RunOutcome | null {
  const target = run.target_version;
  const from = run.from_version ?? "the old version";
  const code = run.code ?? null;

  // Core-derived, no final answer yet.
  if (run.result == null) {
    if (code === "interrupted") return interruptedOutcome(run);
    if (code === "launch_failed") {
      return { tone: "warning", title: "Couldn't start the update.", lines: ["Nothing changed. If it starts after all, this page follows it."] };
    }
    return null;
  }

  switch (run.result) {
    case "succeeded":
      return { tone: "success", title: `Updated to ${target}.`, lines: [], reload: true };
    case "failed": {
      if (code === "stopped") return stoppedOutcome(run);
      const reason = (code && REASON[code]) || "The update stopped.";
      const lines = ["Nothing changed: Lumogis is still running " + from + ".", reason];
      if (code === "backup_failed" || code === "backup_skipped" || code === "backup_partial") {
        lines.push("See Health and backups.");
      }
      if (run.derived) lines.push("If it starts after all, this page follows it.");
      return { tone: "danger", title: "Nothing changed.", lines };
    }
    case "rolled_back": {
      const why =
        code === "migrations_failed"
          ? `${target} changed the database in a way Lumogis could not use.`
          : code === "up_failed"
            ? `${target} did not start.`
            : `${target} did not become healthy in time.`;
      const lines = [why];
      if (run.restored && run.snapshot_id) {
        lines.push(`Lumogis restored the backup from ${snapshotLabel(run.snapshot_id)}; anything saved after it may be lost.`);
      }
      if (run.safety_snapshot_id) {
        lines.push(`Your data from just before going back is kept as backup ${run.safety_snapshot_id}.`);
      }
      return { tone: "warning", title: `Went back to ${from}.`, lines };
    }
    case "rollback_failed": {
      switch (code) {
        case "tags_not_restored":
          return {
            tone: "danger",
            title: DO_NOT_RESTART,
            lines: ["Lumogis could not put the previous versions back under their names.", ...snapshotLines(run)],
            link: { label: "If the update did not finish", href: UNFINISHED_DOC_URL },
            needsAction: true,
          };
        case "safety_backup_failed":
          return {
            tone: "danger",
            title: "Lumogis stopped without changing your data.",
            lines: ["The new version failed and Lumogis could not take a backup of your data, so it did not go back by itself.", ...snapshotLines(run)],
            link: { label: "Going back, step by step", href: GOING_BACK_DOC_URL },
            needsAction: true,
          };
        case "restore_failed":
          return {
            tone: "danger",
            title: "Going back failed.",
            lines: ["Restore the backups below by hand.", ...snapshotLines(run)],
            link: { label: "Going back, step by step", href: GOING_BACK_DOC_URL },
            needsAction: true,
          };
        case "stopped":
          return stoppedOutcome(run);
        default:
          return {
            tone: "danger",
            title: "The update failed and Lumogis could not go back by itself.",
            lines: ["Follow the steps for an update that did not finish.", ...snapshotLines(run)],
            link: { label: "If the update did not finish", href: UNFINISHED_DOC_URL },
            needsAction: true,
          };
      }
    }
  }
}

function interruptedOutcome(run: AppUpdateRun): RunOutcome {
  if (run.phase === "starting" || run.phase === "preflight") {
    return { tone: "warning", title: "The update stopped unexpectedly.", lines: ["Nothing changed; you can try again."] };
  }
  if (run.phase === "downloading" || run.phase === "backing_up") {
    return {
      tone: "danger",
      title: DO_NOT_RESTART,
      lines: ["The update stopped unexpectedly.", ...snapshotLines(run)],
      link: { label: "If the update did not finish", href: UNFINISHED_DOC_URL },
      needsAction: true,
    };
  }
  return {
    tone: "danger",
    title: `The update stopped unexpectedly while ${phaseLabel(run.phase).toLowerCase()}.`,
    lines: ["Check what is running, then go back with the backup below if needed.", ...snapshotLines(run)],
    link: { label: "If the page does not come back", href: PAGE_GONE_DOC_URL },
    needsAction: true,
  };
}

function stoppedOutcome(run: AppUpdateRun): RunOutcome {
  // A finished run always has phase "done", so the copy keys on the result: `failed` means the
  // updater stopped before it restarted anything; `rollback_failed` means it stopped later and
  // the stack may be half updated, or a restore may still be finishing.
  const lines: string[] = [];
  let link: CopyLink | undefined;
  if (run.result === "rollback_failed") {
    lines.push(
      "Lumogis may be half updated, so do not restart it. A restore may still be finishing: wait until docker ps no longer lists a container ending in -lumogis-updater-restore or -lumogis-updater-safety, then follow If the update did not finish.",
    );
    link = { label: "If the update did not finish", href: UNFINISHED_DOC_URL };
  } else {
    lines.push("The update was stopped before Lumogis restarted. Nothing changed.");
    lines.push("A backup may still be finishing; Health and backups shows it. Try again when it is done.");
  }
  lines.push(...snapshotLines(run));
  return {
    tone: run.result === "rollback_failed" ? "danger" : "warning",
    title: "The update was stopped.",
    lines,
    link,
    needsAction: run.result === "rollback_failed",
  };
}
