// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Settings → Knowledge graph → "Fine-tuning" (LUM-960). The numbers the legacy graph
// page let an admin change. Only settings something reads are shown (KG_SETTING_COPY is
// the allowlist), and the graph-only ones only while the graph is running. The server's
// own descriptions are never rendered.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { notifyDone } from "@/copy/feedback";

import {
  fetchKgSettings,
  KG_SETTINGS_QUERY_KEY,
  resetKgSetting,
  saveKgSetting,
  type KgSettingRow,
} from "../../api/kgAdmin";
import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { ErrorState } from "../../components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { describeError, type DescribedError } from "../../copy/errors";
import { help } from "../../copy/help";
import { KG_SETTING_COPY, qualityOrderProblem } from "./kgAdminCopy";

export function KgTuningSection({ graphOn }: { graphOn: boolean }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const [message, setMessage] = useState<DescribedError | null>(null);

  const q = useQuery({
    queryKey: KG_SETTINGS_QUERY_KEY,
    queryFn: ({ signal }) => fetchKgSettings(client, signal),
  });

  const done = (text: string): void => {
    setMessage(null);
    notifyDone(text);
    void qc.invalidateQueries({ queryKey: KG_SETTINGS_QUERY_KEY });
  };
  const fail = (e: unknown): void => setMessage(describeError(e, { action: "save that setting" }));

  const save = useMutation({
    mutationFn: (v: { key: string; value: string }) => saveKgSetting(client, v.key, v.value),
    onSuccess: () => done("Saved."),
    onError: fail,
  });
  const reset = useMutation({
    mutationFn: (key: string) => resetKgSetting(client, key),
    onSuccess: () => done("Back to default."),
    onError: fail,
  });

  const byKey = new Map<string, KgSettingRow>((q.data ?? []).map((r) => [r.key, r]));
  const keys = Object.keys(KG_SETTING_COPY).filter(
    (k) => byKey.has(k) && (!KG_SETTING_COPY[k]!.graphOnly || graphOn),
  );
  const busy = save.isPending || reset.isPending;
  const num = (k: string): number | null => {
    const v = byKey.get(k)?.value;
    return typeof v === "number" ? v : null;
  };

  return (
    <div data-testid="kg-tuning">
      <PageSection title="Fine-tuning" info={help.knowledgeGraph.fineTuning}>
        {q.isPending ? (
          <LoadingPlaceholder label="Loading the settings…">
            <SkeletonText lines={3} />
          </LoadingPlaceholder>
        ) : null}
        {q.isError ? (
          <ErrorState message="Lumogis couldn't load the settings." onRetry={() => void q.refetch()} />
        ) : null}
        {q.data ? (
          <div className="flex flex-col gap-4">
            <p className="m-0 text-sm text-muted-foreground">Changes apply within 30 seconds.</p>
            <ErrorAlert error={message} />
            <ul className="m-0 flex list-none flex-col divide-y divide-border p-0" role="list">
              {keys.map((k) => {
                const row = byKey.get(k)!;
                return (
                  <TuningRow
                    key={`${k}:${String(row.value)}:${row.source}`}
                    row={row}
                    busy={busy}
                    // The server checks each key alone; the page keeps the pair in order.
                    otherQuality={k === "entity_quality_lower" ? num("entity_quality_upper") : k === "entity_quality_upper" ? num("entity_quality_lower") : null}
                    onSave={(value) => {
                      setMessage(null);
                      save.mutate({ key: k, value });
                    }}
                    onReset={() => {
                      setMessage(null);
                      reset.mutate(k);
                    }}
                  />
                );
              })}
            </ul>
            {!graphOn ? (
              <p className="m-0 text-sm text-muted-foreground">
                More settings appear when the knowledge graph is on.
              </p>
            ) : null}
          </div>
        ) : null}
      </PageSection>
    </div>
  );
}

function TuningRow({
  row,
  busy,
  otherQuality,
  onSave,
  onReset,
}: {
  row: KgSettingRow;
  busy: boolean;
  otherQuality: number | null;
  onSave: (value: string) => void;
  onReset: () => void;
}): JSX.Element {
  const copy = KG_SETTING_COPY[row.key]!;
  const [draft, setDraft] = useState(String(row.value));
  const n = Number(draft);
  const finite = draft.trim() !== "" && Number.isFinite(n);
  const changed = draft.trim() !== String(row.value);

  let problem: string | null = null;
  if (finite && otherQuality !== null) {
    problem =
      row.key === "entity_quality_lower" ? qualityOrderProblem(n, otherQuality) : qualityOrderProblem(otherQuality, n);
  }
  const id = `kg-setting-${row.key}`;

  return (
    <li className="flex flex-col gap-2 py-3 text-sm" data-testid={id}>
      <Label htmlFor={id}>{copy.label}</Label>
      <p className="m-0 text-xs text-muted-foreground">{copy.help}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          id={id}
          type="number"
          className="max-w-32"
          min={copy.min}
          max={copy.max}
          step={copy.step}
          value={draft}
          disabled={busy}
          aria-invalid={problem ? true : undefined}
          onChange={(e) => setDraft(e.target.value)}
        />
        <Button
          type="button"
          size="sm"
          disabled={busy || !changed || !finite || problem !== null}
          onClick={() => onSave(String(n))}
        >
          Save
        </Button>
        {row.source === "database" ? (
          <Button type="button" size="sm" variant="outline" disabled={busy} onClick={onReset}>
            Back to default
          </Button>
        ) : null}
      </div>
      <p className="m-0 text-xs text-muted-foreground">Default: {String(row.default)}</p>
      {problem ? (
        <p role="alert" className="m-0 text-xs text-destructive">
          {problem}
        </p>
      ) : null}
    </li>
  );
}
