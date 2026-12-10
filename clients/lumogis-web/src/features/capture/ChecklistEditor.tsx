// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A note's body as a checklist (LUM-977 step 3): one row per item, Enter adds, Backspace on an
// empty item removes, ticked items fold into a section at the bottom. The editor owns its items
// (read from the text once, when it mounts) so an empty item being typed stays on screen while
// the text it emits drops it. A tick changes one mark in the text and nothing else.

import { ChevronDown, ChevronRight, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { LINE_BREAKS, parseChecklist, serializeChecklist, toggleItem, type ChecklistItem } from "./noteChecklist";
import { MAX_CAPTURE_TEXT } from "./sharePrefill";

interface Item extends ChecklistItem {
  id: number;
}

export interface ChecklistEditorProps {
  /** Read once, on mount. */
  text: string;
  onChange?: (text: string) => void;
  disabled?: boolean;
  readOnly?: boolean;
  /** Put the cursor in the last open item on mount. */
  autoFocus?: boolean;
}

const fits = (items: ChecklistItem[]): boolean => serializeChecklist(items).length <= MAX_CAPTURE_TEXT;

export function ChecklistEditor({
  text,
  onChange,
  disabled = false,
  readOnly = false,
  autoFocus = false,
}: ChecklistEditorProps): JSX.Element {
  const nextId = useRef(0);
  const make = (item: ChecklistItem): Item => ({ ...item, id: nextId.current++ });
  const [items, setItems] = useState<Item[]>(() => {
    const parsed = parseChecklist(text) ?? [];
    if (parsed.length === 0 && !readOnly) parsed.push({ checked: false, text: "" });
    return parsed.map(make);
  });
  const [showTicked, setShowTicked] = useState(false);
  const textRef = useRef(text);
  const inputs = useRef(new Map<number, HTMLInputElement>());
  const wantFocus = useRef<{ id: number; caret: number } | null>(null);

  const open = items.filter((i) => !i.checked);
  const ticked = items.filter((i) => i.checked);
  const locked = disabled || readOnly;

  useEffect(() => {
    const want = wantFocus.current;
    if (!want) return;
    const el = inputs.current.get(want.id);
    if (!el) return;
    wantFocus.current = null;
    el.focus();
    el.setSelectionRange(want.caret, want.caret);
  }, [items]);

  useEffect(() => {
    if (!autoFocus) return;
    const last = open[open.length - 1];
    if (last) inputs.current.get(last.id)?.focus();
    // Only on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const send = (next: string): void => {
    if (next === textRef.current) return;
    textRef.current = next;
    onChange?.(next);
  };

  const commit = (next: Item[], focus?: { id: number; caret: number }): void => {
    if (focus) wantFocus.current = focus;
    setItems(next);
    send(serializeChecklist(next));
  };

  const tick = (item: Item): void => {
    if (locked) return;
    const next = items.map((i) => (i.id === item.id ? { ...i, checked: !i.checked } : i));
    setItems(next);
    const index = items.filter((i) => i.text.trim() !== "").findIndex((i) => i.id === item.id);
    if (index >= 0) send(toggleItem(textRef.current, index));
  };

  const type = (item: Item, value: string): void => {
    const next = items.map((i) => (i.id === item.id ? { ...i, text: value } : i));
    // At the limit only a change that does not grow the list goes in, as `maxLength` does.
    if (!fits(next) && value.length > item.text.length) return;
    commit(next);
  };

  const addAfter = (index: number, item: Item): void => {
    const next = [...items.slice(0, index), item, ...items.slice(index)];
    commit(next, { id: item.id, caret: 0 });
  };

  const onKeyDown = (item: Item, group: Item[], e: React.KeyboardEvent<HTMLInputElement>): void => {
    if (locked || e.nativeEvent.isComposing || e.keyCode === 229) return;
    const el = e.currentTarget;
    const at = items.findIndex((i) => i.id === item.id);
    const inGroup = group.findIndex((i) => i.id === item.id);
    if (e.key === "Enter") {
      e.preventDefault();
      // Keep: Enter on the empty item at the end of a list does not stack more empty items.
      if (item.text === "" && group.length > 1 && inGroup === group.length - 1) return;
      const caret = el.selectionStart ?? item.text.length;
      const fresh = make({ checked: item.checked, text: item.text.slice(caret) });
      const next = [
        ...items.slice(0, at),
        { ...item, text: item.text.slice(0, caret) },
        fresh,
        ...items.slice(at + 1),
      ];
      if (!fits(next)) return;
      commit(next, { id: fresh.id, caret: 0 });
      return;
    }
    if (e.key === "Backspace" && item.text === "" && items.length > 1) {
      e.preventDefault();
      const to = group[inGroup - 1] ?? group[inGroup + 1];
      commit(
        items.filter((i) => i.id !== item.id),
        to ? { id: to.id, caret: to.text.length } : undefined,
      );
    }
  };

  const onPaste = (item: Item, e: React.ClipboardEvent<HTMLInputElement>): void => {
    if (locked) return;
    const pasted = e.clipboardData.getData("text");
    if (!pasted) return;
    e.preventDefault();
    const el = e.currentTarget;
    const from = el.selectionStart ?? item.text.length;
    const to = el.selectionEnd ?? from;
    const head = item.text.slice(0, from);
    const tail = item.text.slice(to);
    const at = items.findIndex((i) => i.id === item.id);
    // The ids of the new lines are fixed before the cut is searched for.
    const firstFresh = nextId.current;

    const build = (length: number): { next: Item[]; focus: { id: number; caret: number } } => {
      const lines = pasted
        .slice(0, length)
        .split(LINE_BREAKS)
        .filter((l, n) => n === 0 || l.trim() !== "");
      const rows: Item[] = lines.map((line, n) =>
        n === 0
          ? { ...item, text: head + line }
          : { id: firstFresh + n - 1, checked: item.checked, text: line },
      );
      const last = rows[rows.length - 1]!;
      const caret = last.text.length;
      rows[rows.length - 1] = { ...last, text: last.text + tail };
      return {
        next: [...items.slice(0, at), ...rows, ...items.slice(at + 1)],
        focus: { id: last.id, caret },
      };
    };

    // The longest start of the paste that keeps the note under the server's limit.
    let low = 0;
    let high = pasted.length;
    if (!fits(build(high).next)) {
      while (low < high) {
        const mid = Math.ceil((low + high) / 2);
        if (fits(build(mid).next)) low = mid;
        else high = mid - 1;
      }
      if (low === 0) return;
    }
    const { next, focus } = build(high);
    nextId.current = Math.max(nextId.current, ...next.map((i) => i.id + 1));
    commit(next, focus);
  };

  const row = (item: Item, group: Item[]): JSX.Element => (
    <li key={item.id} className="flex items-center gap-2" data-testid="checklist-item">
      <Checkbox
        checked={item.checked}
        disabled={locked}
        onCheckedChange={() => tick(item)}
        aria-label={`${item.checked ? "Untick" : "Tick"} ${item.text.trim() || "empty item"}`}
      />
      <input
        ref={(el) => {
          if (el) inputs.current.set(item.id, el);
          else inputs.current.delete(item.id);
        }}
        type="text"
        aria-label="List item"
        placeholder="List item"
        value={item.text}
        disabled={disabled}
        readOnly={readOnly}
        onChange={(e) => type(item, e.target.value)}
        onKeyDown={(e) => onKeyDown(item, group, e)}
        onPaste={(e) => onPaste(item, e)}
        className={`min-w-0 flex-1 border-0 bg-transparent px-1 py-1.5 text-base outline-none placeholder:text-muted-foreground ${
          item.checked ? "text-muted-foreground line-through" : ""
        }`}
      />
    </li>
  );

  return (
    <div data-testid="checklist" className="min-h-40 px-1 py-1">
      <ul className="m-0 list-none p-0">{open.map((i) => row(i, open))}</ul>
      {!locked ? (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          onClick={() => {
            const fresh = make({ checked: false, text: "" });
            addAfter(items.length, fresh);
          }}
        >
          <Plus aria-hidden="true" />
          Add item
        </Button>
      ) : null}
      {ticked.length > 0 ? (
        <div className="mt-2 border-t pt-1">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={showTicked}
            className="text-muted-foreground"
            onClick={() => setShowTicked((v) => !v)}
          >
            {showTicked ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            {ticked.length} ticked {ticked.length === 1 ? "item" : "items"}
          </Button>
          {showTicked ? <ul className="m-0 list-none p-0">{ticked.map((i) => row(i, ticked))}</ul> : null}
        </div>
      ) : null}
    </div>
  );
}
