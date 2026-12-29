// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// `/lists` (LUM-1198): every to-do list in the household's Home Assistant, each with its open
// items, an Add box and tick boxes; ticked items wait in a closed part. Home Assistant is the
// only store, so the page asks again every five seconds while it is visible and stands still
// while a change of its own is on the way.

import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ListChecks } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";

import { EmptyState } from "@/components/page/EmptyState";
import { ErrorState } from "@/components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { PageHeader } from "@/components/page/PageHeader";
import { PageSection } from "@/components/page/PageSection";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";

import { ApiError } from "../../api/client";
import { addListItem, getLists, setListItemDone, type HouseList, type ListItem } from "../../api/lists";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { NETWORK_ERROR_COPY } from "../../copy/errors";
import { help } from "../../copy/help";
import { pageDocs } from "../../copy/helpDocs";
import * as copy from "./listsCopy";

const QUERY_KEY = ["lists"] as const;
const WRITE_KEY = ["lists", "write"] as const;
const REFRESH_MS = 5_000;

function errorCode(err: unknown): string | undefined {
  return err instanceof ApiError ? err.code : undefined;
}

function errorText(err: unknown): string {
  // `fetch` rejects with a TypeError when Lumogis can't be reached.
  if (err instanceof TypeError) return NETWORK_ERROR_COPY;
  return copy.LIST_ERRORS[errorCode(err) ?? ""] ?? copy.CHANGE_FAILED;
}

/**
 * After a change: read the lists again, unless another change is still on the way. The change
 * does not wait for the read, so the Add box is free as soon as the add itself is done.
 */
function useRefreshAfterWrite(): () => void {
  const qc = useQueryClient();
  return () => {
    if (qc.isMutating({ mutationKey: WRITE_KEY }) === 1) void qc.invalidateQueries({ queryKey: QUERY_KEY });
  };
}

function AddBox({ list }: { list: HouseList }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const refresh = useRefreshAfterWrite();
  const [text, setText] = useState("");
  const [note, setNote] = useState<{ error: boolean; text: string } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const add = useMutation({
    mutationKey: WRITE_KEY,
    // Without signal it fails at once and says so, instead of waiting.
    networkMode: "always",
    mutationFn: (value: string) => addListItem(client, list.id, value),
    onMutate: async () => {
      setNote(null);
      await qc.cancelQueries({ queryKey: QUERY_KEY });
    },
    onSuccess: (res, value) => {
      setText("");
      if (res.result === "already_there") setNote({ error: false, text: copy.ALREADY_THERE(value) });
    },
    // The text stays in the box after any failure.
    onError: (err, value) =>
      setNote({ error: true, text: errorCode(err) === "list_write_unknown" ? copy.MAY_BE_THERE(value) : errorText(err) }),
    onSettled: refresh,
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    input.current?.focus();
    const value = text.trim();
    if (value !== "" && !add.isPending) add.mutate(value);
  };

  return (
    <div className="mb-2">
      <form onSubmit={submit} className="flex gap-2">
        <Input
          ref={input}
          aria-label={copy.ADD_LABEL(list.name)}
          placeholder={copy.ADD_PLACEHOLDER}
          maxLength={200}
          value={text}
          readOnly={add.isPending}
          onChange={(e) => setText(e.target.value)}
          className="min-h-11 flex-1"
        />
        <Button type="submit" className="min-h-11" disabled={text.trim() === "" || add.isPending}>
          {copy.ADD_BUTTON}
        </Button>
      </form>
      {note ? (
        <p role={note.error ? "alert" : "status"} className={`m-0 pt-1 text-sm ${note.error ? "text-destructive" : "text-muted-foreground"}`}>
          {note.text}
        </p>
      ) : null}
    </div>
  );
}

function ItemRow({ list, item, onError }: { list: HouseList; item: ListItem; onError(message: string | null): void }): JSX.Element {
  const { client } = useAuth();
  const qc = useQueryClient();
  const refresh = useRefreshAfterWrite();
  const show = (uid: string, done: boolean) =>
    qc.setQueryData<HouseList[]>(QUERY_KEY, (all) =>
      all?.map((l) => (l.id === list.id ? { ...l, items: l.items.map((i) => (i.uid === uid ? { ...i, done } : i)) } : l)),
    );
  const tick = useMutation({
    mutationKey: WRITE_KEY,
    networkMode: "always",
    mutationFn: ({ uid, done }: { uid: string; done: boolean }) => setListItemDone(client, list.id, uid, done),
    // Shows at once; goes back if Home Assistant did not take it.
    onMutate: async ({ uid, done }) => {
      onError(null);
      await qc.cancelQueries({ queryKey: QUERY_KEY });
      show(uid, done);
    },
    onError: (err, { uid, done }) => {
      show(uid, !done);
      onError(errorCode(err) === "list_write_unknown" ? copy.MAY_BE_TICKED : errorText(err));
    },
    onSettled: refresh,
  });
  const { uid } = item;

  return (
    <li>
      <label className="flex min-h-11 items-center gap-3 py-1 text-sm">
        <Checkbox
          checked={item.done}
          disabled={!list.can_tick || uid === null}
          onCheckedChange={(checked) => {
            if (uid !== null) tick.mutate({ uid, done: checked === true });
          }}
        />
        <span className={`min-w-0 break-words ${item.done ? "text-muted-foreground line-through" : ""}`}>{item.text}</span>
      </label>
    </li>
  );
}

function ListCard({ list }: { list: HouseList }): JSX.Element {
  const [error, setError] = useState<string | null>(null);
  const open = list.items.filter((i) => !i.done);
  const ticked = list.items.filter((i) => i.done);
  // A ticked row moves between the two parts, so the error line belongs to the list, not the row.
  const row = (item: ListItem, index: number) => (
    <ItemRow key={item.uid ?? `${index}:${item.text}`} list={list} item={item} onError={setError} />
  );

  if (!list.readable) {
    return (
      <PageSection title={list.name}>
        <p className="m-0 text-sm text-muted-foreground">{copy.UNREADABLE}</p>
      </PageSection>
    );
  }
  return (
    <PageSection title={list.name}>
      {list.can_add ? <AddBox list={list} /> : null}
      {!list.can_add && !list.can_tick ? <p className="m-0 pb-2 text-sm text-muted-foreground">{copy.READ_ONLY}</p> : null}
      {error ? (
        <p role="alert" className="m-0 pb-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}
      {open.length === 0 ? (
        <p className="m-0 py-2 text-sm text-muted-foreground">{copy.NOTHING_OPEN}</p>
      ) : (
        <ul role="list" className="m-0 list-none p-0">
          {open.map(row)}
        </ul>
      )}
      {ticked.length > 0 ? (
        <Collapsible>
          <CollapsibleTrigger className="group flex min-h-11 items-center gap-1 text-sm text-muted-foreground">
            <ChevronDown className="size-4 -rotate-90 transition-transform group-data-[panel-open]:rotate-0" aria-hidden="true" />
            {copy.TICKED(ticked.length)}
          </CollapsibleTrigger>
          <CollapsibleContent>
            <ul role="list" className="m-0 list-none p-0">
              {ticked.map(row)}
            </ul>
          </CollapsibleContent>
        </Collapsible>
      ) : null}
      {list.more > 0 ? <p className="m-0 pt-1 text-sm text-muted-foreground">{copy.MORE_ITEMS(list.more)}</p> : null}
    </PageSection>
  );
}

export function ListsPage(): JSX.Element {
  const { client } = useAuth();
  const user = useUser();
  const writing = useIsMutating({ mutationKey: WRITE_KEY }) > 0;
  const lists = useQuery({
    queryKey: QUERY_KEY,
    queryFn: ({ signal }) => getLists(client, signal),
    refetchInterval: (query) =>
      writing || errorCode(query.state.error) === "house_not_connected" ? false : REFRESH_MS,
    refetchIntervalInBackground: false,
    // Coming back to the tab must not read over a change that is on the way.
    refetchOnWindowFocus: !writing,
    networkMode: "always",
    retry: false,
  });
  const notConnected = errorCode(lists.error) === "house_not_connected";

  let body: JSX.Element;
  if (notConnected) {
    const admin = user?.role === "admin";
    body = (
      <EmptyState
        title={copy.NOT_CONNECTED_TITLE}
        helperText={admin ? copy.NOT_CONNECTED_ADMIN : copy.NOT_CONNECTED_MEMBER}
        icon={<ListChecks aria-hidden="true" />}
        actions={admin ? [{ label: copy.CONNECT_HOME_ASSISTANT, href: "/settings/home-assistant", primary: true }] : []}
      />
    );
  } else if (lists.data === undefined) {
    body = lists.isError ? (
      <ErrorState
        title={copy.LOAD_FAILED}
        message={errorText(lists.error)}
        onRetry={() => void lists.refetch()}
      />
    ) : (
      <LoadingPlaceholder label={copy.LOADING_LISTS}>
        <SkeletonText lines={4} />
      </LoadingPlaceholder>
    );
  } else if (lists.data.length === 0) {
    body = <EmptyState title={copy.NO_LISTS_TITLE} helperText={copy.NO_LISTS_HELP} icon={<ListChecks aria-hidden="true" />} />;
  } else {
    body = (
      <>
        {lists.isError ? (
          <p role="status" className="m-0 pb-3 text-sm text-muted-foreground">
            {copy.OUT_OF_DATE}
          </p>
        ) : null}
        {lists.data.map((list) => (
          <ListCard key={list.id} list={list} />
        ))}
      </>
    );
  }

  return (
    <>
      <PageHeader
        title={copy.LISTS_TITLE}
        description={help.lists.page}
        info={help.lists.about}
        docs={pageDocs("lists")}
      />
      {body}
    </>
  );
}
