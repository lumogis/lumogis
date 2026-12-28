// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Host-side Postgres helpers for e2e specs (onboarding reset). CI publishes
// postgres via tests/compose/docker-compose.web-e2e-ci.yml; local runs may use compose exec.
//
// Three attempts, in order: host psql, the configured compose project, then the
// dev stack. The last one matters because the first two are both CI-shaped —
// host psql needs a published port and a psql binary, and the configured
// compose defaults carry config/test.env.example, whose COMPOSE_PROJECT_NAME is
// `lumogis-test`. A developer running `docker compose up` gets project
// `lumogis` from .env, so compose looks for postgres in a project that does not
// exist and reports "service postgres is not running". That made every
// DB-seeded spec fail in beforeEach on a perfectly healthy local stack.

import { spawnSync as nodeSpawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../../");

export type SpawnSyncFn = typeof nodeSpawnSync;

function composeFileList(): string[] {
  const raw =
    process.env.LUMOGIS_E2E_COMPOSE_FILES ?? "docker-compose.yml:tests/compose/docker-compose.web-e2e-ci.yml";
  return raw
    .split(":")
    .map((f) => f.trim())
    .filter(Boolean);
}

function spawnOk(
  spawnSync: SpawnSyncFn,
  command: string,
  args: string[],
  opts: { cwd?: string; env?: NodeJS.ProcessEnv } = {},
): boolean {
  const r = spawnSync(command, args, {
    stdio: "pipe",
    timeout: 30_000,
    cwd: opts.cwd,
    env: opts.env ?? process.env,
  });
  return r.error === undefined && r.status === 0;
}

/**
 * Clear onboarding completion so the gate shows on next authenticated load.
 *
 * @param deps.spawnSync — optional override for tests (defaults to `node:child_process.spawnSync`).
 */
export function resetOnboardingCompletedAt(
  smokeEmail: string,
  deps: { spawnSync?: SpawnSyncFn } = {},
): void {
  const escaped = smokeEmail.replace(/'/g, "''");
  runPsqlSql(`UPDATE users SET onboarding_completed_at = NULL WHERE email = '${escaped}';`, deps);
}

function runPsqlSql(sql: string, deps: { spawnSync?: SpawnSyncFn } = {}): void {
  const spawnSync = deps.spawnSync ?? nodeSpawnSync;
  const pgUser = process.env.POSTGRES_USER ?? "lumogis";
  const pgDb = process.env.POSTGRES_DB ?? "lumogis";
  const pgHost = process.env.POSTGRES_HOST ?? "127.0.0.1";
  const pgPort = process.env.POSTGRES_PORT ?? "5432";
  const pgPassword = process.env.POSTGRES_PASSWORD ?? "lumogis-dev";

  const psqlArgs = ["-h", pgHost, "-p", String(pgPort), "-U", pgUser, "-d", pgDb, "-c", sql];
  const pgEnv = { ...process.env, PGPASSWORD: pgPassword };

  if (spawnOk(spawnSync, "psql", psqlArgs, { env: pgEnv })) {
    return;
  }

  const envFile = process.env.LUMOGIS_E2E_ENV_FILE ?? "config/test.env.example";
  const files = composeFileList();

  if (composeExecOk(spawnSync, { files, envFile, pgUser, pgDb, sql })) {
    return;
  }

  // The dev stack, as a last resort. Skipped when either knob was set
  // explicitly — an operator who named compose files or an env file meant them,
  // and silently querying a different project would be worse than failing.
  const configured =
    process.env.LUMOGIS_E2E_COMPOSE_FILES !== undefined ||
    process.env.LUMOGIS_E2E_ENV_FILE !== undefined;
  if (
    !configured &&
    composeExecOk(spawnSync, {
      files: ["docker-compose.yml"],
      envFile: ".env",
      pgUser,
      pgDb,
      sql,
    })
  ) {
    return;
  }

  throw new Error(
    "Could not run psql for e2e helper. Tried host psql " +
      `(${pgHost}:${pgPort}), compose project from ${envFile}` +
      (configured ? "" : ", and the dev stack from .env") +
      ". Ensure the stack is up and POSTGRES_* reaches Postgres.",
  );
}

/** One `docker compose ... exec -T postgres psql -c <sql>` attempt. */
function composeExecOk(
  spawnSync: SpawnSyncFn,
  opts: { files: string[]; envFile: string; pgUser: string; pgDb: string; sql: string },
): boolean {
  const composeArgs: string[] = ["compose"];
  for (const f of opts.files) {
    composeArgs.push("-f", f);
  }
  composeArgs.push(
    "--env-file",
    opts.envFile,
    "exec",
    "-T",
    "postgres",
    "psql",
    "-U",
    opts.pgUser,
    "-d",
    opts.pgDb,
    "-c",
    opts.sql,
  );

  return spawnOk(spawnSync, "docker", composeArgs, { cwd: REPO_ROOT });
}

/**
 * Clear wow-path dismissal so cards may show on next `/chat` load (LUM-216).
 */
export function resetWowDismissedAt(
  smokeEmail: string,
  deps: { spawnSync?: SpawnSyncFn } = {},
): void {
  const escaped = smokeEmail.replace(/'/g, "''");
  runPsqlSql(`UPDATE users SET wow_dismissed_at = NULL WHERE email = '${escaped}';`, deps);
}

/**
 * Ensure onboarding is complete for wow gate eligibility (LUM-216 e2e).
 */
export function ensureOnboardingCompletedAt(
  smokeEmail: string,
  deps: { spawnSync?: SpawnSyncFn } = {},
): void {
  const escaped = smokeEmail.replace(/'/g, "''");
  runPsqlSql(
    `UPDATE users SET onboarding_completed_at = COALESCE(onboarding_completed_at, NOW()) WHERE email = '${escaped}';`,
    deps,
  );
}

/**
 * Seed non-staged personal entities for the smoke user (LUM-216).
 */
export function seedWowEntitiesForSmokeUser(
  smokeEmail: string,
  count = 3,
  deps: { spawnSync?: SpawnSyncFn } = {},
): void {
  const escaped = smokeEmail.replace(/'/g, "''");
  const n = Math.max(1, Math.min(count, 10));
  runPsqlSql(
    `INSERT INTO entities (entity_id, user_id, name, entity_type, mention_count, scope, is_staged)
     SELECT gen_random_uuid(), u.id, 'E2E Wow Entity ' || gs.n, 'Person', gs.n, 'personal', FALSE
     FROM users u
     CROSS JOIN generate_series(1, ${n}) AS gs(n)
     WHERE u.email = '${escaped}';`,
    deps,
  );
}

/**
 * LUM-960 — seed ONE staged (waiting-for-a-decision) personal entry for a user.
 *
 * The review queue lists at most 20 items, oldest first within a priority, so the row gets a
 * `created_at` far in the past: it lands inside the 20 on any stack with fewer than 20 older
 * waiting items.
 */
export function seedStagedEntityForUser(
  email: string,
  name: string,
  deps: { spawnSync?: SpawnSyncFn } = {},
): void {
  const escapedEmail = email.replace(/'/g, "''");
  const escapedName = name.replace(/'/g, "''");
  runPsqlSql(
    `INSERT INTO entities (entity_id, user_id, name, entity_type, mention_count, scope, is_staged, extraction_quality, created_at)
     SELECT gen_random_uuid(), u.id, '${escapedName}', 'Person', 1, 'personal', TRUE, 0.5, TIMESTAMPTZ '2000-01-01'
     FROM users u
     WHERE u.email = '${escapedEmail}';`,
    deps,
  );
}

/**
 * LUM-1011 — seed ONE personal document row for a user, without an upload.
 *
 * The CI lane's slim stack has no embedder (no Ollama), so a real upload never becomes a
 * `file_index` row: ingest embeds before it inserts. `member_isolation.spec.ts` needs a document
 * per household member to prove that one member's library is not the other's, so it writes the
 * row directly. A zero-chunk row is enough for the list and the detail page; nothing here
 * indexes anything. Idempotent per (user, path): a row that exists is left alone (the unique index is partial, so ON CONFLICT cannot name it).
 */
export function seedPersonalDocumentRow(
  email: string,
  filePath: string,
  deps: { spawnSync?: SpawnSyncFn } = {},
): void {
  const escapedEmail = email.replace(/'/g, "''");
  const escapedPath = filePath.replace(/'/g, "''");
  runPsqlSql(
    `INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope)
     SELECT '${escapedPath}', 'e2e-seed', 'md', 0, u.id, 'personal'
     FROM users u
     WHERE u.email = '${escapedEmail}'
       AND NOT EXISTS (
         SELECT 1 FROM file_index f WHERE f.user_id = u.id AND f.file_path = '${escapedPath}'
       );`,
    deps,
  );
}
