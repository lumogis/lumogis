// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The side panel. It holds which view shows and starts a run; closing it ends that run. A search
// asked for in chat runs in the background (fromChat.ts); the panel only holds its switch.

import { useCallback, useEffect, useRef, useState, type JSX } from "react";

import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";

import { browserDeps } from "./browserDeps";
import { disconnect, getConnection, type Connection } from "./connection";
import { COPY, ENDINGS } from "./copy";
import { HomeError, homeFor } from "./home";
import { runSearch, type Progress, type RunResult } from "./run";
import { allowedSites, allowSite, removeSite } from "./siteAccess";
import { FACEBOOK_HOST, GUMTREE_HOST } from "./sites";
import { isSwitchedOn, setSwitch } from "./switch";
import type { BrowserStatus } from "./types";
import type { Wish } from "./wish";
import { AskView, type Form } from "./views/AskView";
import { ConnectView } from "./views/ConnectView";
import { ResultView } from "./views/ResultView";
import { RunningView } from "./views/RunningView";
import { defaultEbay } from "./views/siteChoice";
import { Notice } from "./views/shared";
import { WarningView } from "./views/WarningView";

type Search = { wish: Wish; host: string };

export function Panel(): JSX.Element {
  const [connection, setConnection] = useState<Connection | null>();
  const [status, setStatus] = useState<BrowserStatus | null>(null);
  const [told, setTold] = useState<string[]>([]);
  const [allowed, setAllowed] = useState<string[]>([]);
  const [notice, setNotice] = useState("");
  // Home answered 401. It also does that when its database is briefly away, so the connection stays.
  const [refused, setRefused] = useState(false);
  const [warning, setWarning] = useState<Search | null>(null);
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [result, setResult] = useState<RunResult | null>(null);
  const [fromChat, setFromChat] = useState(false);
  const [form, setForm] = useState<Form>(() => ({
    words: "", maxPrice: "", distance: "", must: "", picked: FACEBOOK_HOST, typed: "", ebay: defaultEbay(navigator.language),
  }));
  const abort = useRef<AbortController | null>(null);
  // A second press before the view has changed must not start a second run.
  const starting = useRef(false);
  const homeHost = connection ? new URL(connection.origin).hostname : "";

  useEffect(() => {
    const stored_ = [getConnection(), chrome.storage.local.get("told"), chrome.storage.session.get("result"), isSwitchedOn()] as const;
    void Promise.all(stored_).then(
      ([stored, local, session, on]) => {
        setFromChat(on);
        setTold((local.told as string[] | undefined) ?? []);
        setResult((session.result as RunResult | undefined) ?? null);
        setConnection(stored);
      },
    );
  }, []);

  const forget = useCallback(async (): Promise<void> => {
    await disconnect();
    setFromChat(false);
    await chrome.storage.session.remove("result");
    setResult(null);
    setStatus(null);
    setNotice("");
    setRefused(false);
    setConnection(null);
  }, []);

  useEffect(() => {
    if (!connection) return;
    void allowedSites(new URL(connection.origin).hostname).then(setAllowed);
    homeFor(connection)
      .status()
      .then(
        (next) => {
          setStatus(next);
          setRefused(false);
        },
        (error: unknown) => {
          if (error instanceof HomeError && error.code === "disconnected") setRefused(true);
          else setNotice(ENDINGS.home_unreachable);
        },
      );
  }, [connection]);

  /** Call straight from a button press: Chrome's question needs it. */
  const start = ({ wish, host }: Search): void => {
    if (!connection || starting.current) return;
    starting.current = true;
    const asked = allowSite(host);
    void (async () => {
      setWarning(null);
      setNotice("");
      if (!(await asked)) {
        setNotice(COPY.siteRefused);
        return;
      }
      if (!told.includes(host)) {
        setTold([...told, host]);
        await chrome.storage.local.set({ told: [...told, host] });
      }
      setAllowed(await allowedSites(homeHost));
      const controller = new AbortController();
      abort.current = controller;
      setProgress(null);
      setResult(null);
      setRunning(true);
      const done = await runSearch({
        wish,
        site: host,
        signal: controller.signal,
        deps: browserDeps(connection),
        onProgress: (p) => setProgress({ ...p }),
      });
      setRunning(false);
      setRefused(done.ending === "disconnected");
      setResult(done);
      await chrome.storage.session.set({ result: done });
    })().finally(() => (starting.current = false));
  };

  const search = (wish: Wish, host: string): void => {
    if (told.includes(host)) start({ wish, host });
    else setWarning({ wish, host });
  };

  const remove = async (host: string): Promise<void> => {
    await removeSite(host);
    // A typed site's row goes with its permission; the three fixed rows stay.
    if (host !== GUMTREE_HOST) setForm((f) => (f.picked === host ? { ...f, picked: FACEBOOK_HOST } : f));
    setAllowed(await allowedSites(homeHost));
  };

  const toggle = (on: boolean): void => {
    setFromChat(on);
    void setSwitch(on);
  };

  const again = (): void => {
    setResult(null);
    void chrome.storage.session.remove("result");
  };

  let view: JSX.Element;
  if (connection === undefined) view = <Notice>{COPY.loading}</Notice>;
  else if (connection === null) view = <ConnectView onConnected={(c) => { setNotice(""); setConnection(c); }} />;
  else if (status && status.api !== 1) view = <Notice alert>{ENDINGS.mismatch}</Notice>;
  else if (running) view = <RunningView progress={progress} onStop={() => abort.current?.abort()} />;
  else if (warning) view = <WarningView host={warning.host} onGo={() => start(warning)} onNot={() => setWarning(null)} />;
  else if (result) view = <ResultView result={result} onNew={again} />;
  else {
    view = (
      <>
        {refused ? <Notice alert>{ENDINGS.disconnected}</Notice> : null}
        {status && status.model === null ? <Notice alert>{ENDINGS.no_home_model}</Notice> : null}
        {status?.model && !status.model_tested ? <Notice>{COPY.untested}</Notice> : null}
        <AskView
          form={form}
          allowed={allowed}
          homeHost={homeHost}
          notice={notice}
          disabled={status !== null && status.model === null}
          onChange={setForm}
          onRemove={(host) => void remove(host)}
          onSearch={search}
        />
        {status?.searches ? (
          <div className="flex flex-col gap-1.5 border-t border-border pt-3">
            <div className="flex items-center justify-between gap-2">
              <span id="from-chat" className="text-sm font-medium">
                {COPY.fromChat}
              </span>
              <Switch aria-labelledby="from-chat" checked={fromChat} onCheckedChange={toggle} />
            </div>
            <p className="m-0 text-xs text-muted-foreground">{COPY.fromChatHelp}</p>
          </div>
        ) : null}
      </>
    );
  }

  return (
    <main className="flex min-h-full flex-col gap-3 p-4">
      {view}
      {connection && !running ? (
        <Button type="button" variant="link" size="sm" className="self-center" onClick={() => void forget()}>
          {COPY.disconnect}
        </Button>
      ) : null}
    </main>
  );
}
