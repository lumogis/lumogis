export const VOCABULARY_ALLOWLIST: Array<{ file: string; word: string; count: number; reason: string }> = [
  { file: "features/documents/DocumentDetailView.tsx", word: "index", count: 2, reason: "About the document search index, not what Lumogis remembers; the memory entry (LUM-1073) covers capture copy." },
  { file: "features/documents/DocumentDetailView.tsx", word: "indexed", count: 1, reason: "About the document search index, not what Lumogis remembers; the memory entry (LUM-1073) covers capture copy." },
  { file: "features/email/EmailSearchBar.tsx", word: "indexed", count: 1, reason: "About the document search index, not what Lumogis remembers; the memory entry (LUM-1073) covers capture copy." },
  { file: "features/models/LocalModelsBlock.tsx", word: "index", count: 1, reason: "About the document search index, not what Lumogis remembers; the memory entry (LUM-1073) covers capture copy." },
  { file: "features/admin/AdminSearchSettingsView.tsx", word: "orchestrator", count: 1, reason: "Admin Health page only: the literal command `docker compose logs orchestrator`; the service name is what the operator types." },
  { file: "copy/startup.ts", word: "orchestrator", count: 1, reason: "Signed-out starting page, shown to whoever runs Lumogis: the literal command docker compose logs orchestrator; the service name is what the operator types." },
  { file: "features/auth/ForgotPasswordPage.tsx", word: "orchestrator", count: 1, reason: "Signed-out page, shown to whoever runs Lumogis: the literal recovery command `cd orchestrator && python -m scripts.reset_password`." },
];

export const RAW_ERROR_ALLOWLIST: Array<{ file: string; expr: string; count: number; reason: string }> = [
  { file: "features/auth/passwordResetErrors.ts", expr: "err.message", count: 1, reason: "Rebuilt into an ApiError only so describeError can read its status; the text reaches admins' details, never the sentence (LUM-1016 verify-plan)." },
  { file: "features/chat/ChatStream.ts", expr: "err.message", count: 1, reason: "toMessage() output goes to onError \u2192 streamError, which ChatPage passes through humaniseStreamError, so the raw text never reaches the page (LUM-1016 plan, Prior art)." },
  { file: "features/me/MeProfileView.tsx", expr: "e.message", count: 1, reason: "Narrowed by instanceof FormProblem: a local class whose message is this view's own form copy, never server text." },
  { file: "pwa/captureOutbox.ts", expr: "err.message", count: 1, reason: "Narrowed by instanceof CaptureOutboxError (fixed copy); every other Error goes through describeError." },
  { file: "pwa/webPushBrowser.ts", expr: "e.message", count: 1, reason: "Wraps the browser's subscribe failure in PushSubscribeError; PushOptIn renders fixed copy after Pass 2, not this text (LUM-1016 plan)." },
];
