// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — after an undo: the rule that had sorted the mail, to switch off or keep.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";

import { moveFailure } from "../../api/emailMoves";
import { switchRule, type RuleItem } from "../../api/meEmailLabels";
import { useAuth } from "../../auth/AuthProvider";
import { ruleSentence } from "./ruleSentence";

export function RuleQuestion({
  rule,
  name,
  onChanged,
}: {
  rule: RuleItem;
  /** The name of the rule's category or label. */
  name: string;
  onChanged?: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const queryClient = useQueryClient();
  const [kept, setKept] = useState(false);
  const off = useMutation({
    mutationFn: () => switchRule(client, rule.rule_id, false),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["email-labels", "rules"] });
      onChanged?.();
    },
  });
  const sentence = ruleSentence(rule.match, name, ", goes to ");
  if (off.isSuccess || kept) {
    return (
      <p className="m-0" role="status">
        {kept ? "The rule stays on" : "The rule is switched off"}: {sentence}.
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span>You also have this rule: {sentence}. Switch it off?</span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={off.isPending}
        onClick={() => off.mutate()}
      >
        Switch it off
      </Button>
      <Button type="button" variant="ghost" size="sm" onClick={() => setKept(true)}>
        Keep it
      </Button>
      {off.isError ? (
        <span className="text-destructive" role="alert">
          {moveFailure(off.error, "Couldn't switch it off. Try again.")}
        </span>
      ) : null}
    </div>
  );
}
