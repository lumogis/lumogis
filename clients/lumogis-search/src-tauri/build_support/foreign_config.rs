// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

//! Decide whether `TAURI_CONFIG` belongs to another app (LUM-1065).
//!
//! Included by `build.rs` (via `#[path]`) and, under `#[cfg(test)]`, by `src/lib.rs`, so
//! `cargo test` runs the tests below. Uses `serde_json` only.

/// The top-level `"identifier"` string of a Tauri config JSON, or `None`.
pub fn own_identifier(tauri_conf_json: &str) -> Option<String> {
    let v: serde_json::Value = serde_json::from_str(tauri_conf_json).ok()?;
    v.as_object()?.get("identifier")?.as_str().map(str::to_owned)
}

/// `true` only when `tauri_config` is `Some`, parses as a JSON object, and has a top-level
/// `"identifier"` string that differs from `own_identifier`. A missing env, unparseable
/// JSON, a non-object, or a missing or non-string identifier all give `false`.
pub fn is_foreign_tauri_config(tauri_config: Option<&str>, own_identifier: &str) -> bool {
    match tauri_config.and_then(self::own_identifier) {
        Some(id) => id != own_identifier,
        None => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const OWN: &str = "com.example.a";

    #[test]
    fn own_identifier_reads_top_level() {
        assert_eq!(
            own_identifier(r#"{"identifier":"com.example.a"}"#),
            Some("com.example.a".to_string())
        );
    }

    #[test]
    fn own_identifier_none_when_missing() {
        assert_eq!(own_identifier(r#"{"productName":"x"}"#), None);
    }

    #[test]
    fn unset_is_not_foreign() {
        assert!(!is_foreign_tauri_config(None, OWN));
    }

    #[test]
    fn same_identifier_is_not_foreign() {
        assert!(!is_foreign_tauri_config(
            Some(r#"{"identifier":"com.example.a"}"#),
            OWN
        ));
    }

    #[test]
    fn different_identifier_is_foreign() {
        let conf = r#"{"identifier":"com.example.other","bundle":{"externalBin":["binaries/x"]}}"#;
        assert!(is_foreign_tauri_config(Some(conf), OWN));
    }

    #[test]
    fn patch_without_identifier_is_not_foreign() {
        let patch = include_str!("../tauri.wdio-e2e.conf.json");
        assert!(!is_foreign_tauri_config(Some(patch), OWN));
    }

    #[test]
    fn client_only_conf_is_not_foreign() {
        let own = own_identifier(include_str!("../tauri.conf.json")).expect("own identifier");
        let client_only = include_str!("../tauri.client-only.conf.json");
        assert!(!is_foreign_tauri_config(Some(client_only), &own));
    }

    #[test]
    fn unparseable_is_not_foreign() {
        assert!(!is_foreign_tauri_config(Some("not json"), OWN));
    }

    #[test]
    fn non_object_is_not_foreign() {
        assert!(!is_foreign_tauri_config(Some("[1,2]"), OWN));
    }

    #[test]
    fn nested_identifier_only_is_not_foreign() {
        let conf = r#"{"app":{"identifier":"com.example.other"}}"#;
        assert!(!is_foreign_tauri_config(Some(conf), OWN));
    }
}
