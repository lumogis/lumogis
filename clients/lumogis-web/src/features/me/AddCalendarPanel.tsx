// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Adding a calendar: pick where it is, paste the private link or type the login,
// Check, then Add calendar. The same form changes the link or login of a calendar
// that is there (`changing`), without asking for a name. A link and a password live only in this component's
// state: nothing here puts them into a message, a URL or storage, and no answer
// from the server carries them back.
import { useMutation } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { addCalendar, checkCalendar, type CalendarAccess, type CalendarCheck } from "../../api/calendars";
import { ApiError } from "../../api/client";
import { useAuth } from "../../auth/AuthProvider";
import { PageSection } from "../../components/page/PageSection";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { RadioGroup, RadioGroupItem } from "../../components/ui/radio-group";
import { Field, FormError } from "../credentials/forms/FormParts";
import { isSecretEntered } from "../credentials/forms/secrets";

type ProviderId = "google" | "icloud" | "proton" | "outlook" | "link" | "login";

interface Provider {
  id: ProviderId;
  label: string;
  /** The name offered when the calendar has none of its own. */
  name: string;
  kind: "link" | "login";
  steps: ReadonlyArray<string>;
  /** iCloud's server address is filled in, not asked for. */
  baseUrl?: string;
}

const PROVIDERS: ReadonlyArray<Provider> = [
  {
    id: "google",
    label: "Google",
    name: "Google calendar",
    kind: "link",
    steps: [
      "On a computer, open Google Calendar and go to Settings.",
      "Pick your calendar's name, then Integrate calendar.",
      'Copy "Secret address in iCal format".',
    ],
  },
  {
    id: "icloud",
    label: "iCloud",
    name: "iCloud calendar",
    kind: "login",
    baseUrl: "https://caldav.icloud.com",
    steps: [
      "Sign in at account.apple.com and make an app-specific password.",
      "Type your Apple Account email and that password here. Your normal password doesn't work here.",
    ],
  },
  {
    id: "proton",
    label: "Proton",
    name: "Proton calendar",
    kind: "link",
    steps: [
      "In Proton Calendar on the web, open Settings and pick the calendar.",
      "Under Share with anyone, make a link with full view and copy it.",
    ],
  },
  {
    id: "outlook",
    label: "Outlook",
    name: "Outlook calendar",
    kind: "link",
    steps: [
      "On outlook.com, open Settings, Calendar, Shared calendars.",
      "Publish a calendar with all details, then copy the ICS link.",
    ],
  },
  {
    id: "link",
    label: "Another calendar, by link",
    name: "Calendar",
    kind: "link",
    steps: ["Any private link that ends in .ics or begins with webcal."],
  },
  {
    id: "login",
    label: "Another calendar, by login (CalDAV)",
    name: "Calendar",
    kind: "login",
    steps: [
      "Nextcloud: https://your-address/remote.php/dav",
      "Fastmail: https://caldav.fastmail.com",
    ],
  },
];

/** A sentence for each problem code of the check. */
function problem(code: string | null | undefined, provider: Provider): string {
  switch (code) {
    case "credential":
      return provider.id === "icloud"
        ? "Lumogis can't sign in. Check the username and password. Use an app-specific password."
        : "Lumogis can't sign in. Check the username and password.";
    case "link_gone":
      return "This link doesn't work. It may have been reset, or a part is missing. Copy it again.";
    case "not_a_calendar":
      return provider.kind === "link"
        ? "There is an answer, but no calendar. Copy the private iCal link, not the address of the page."
        : "There is no calendar at this address.";
    case "address_refused":
      return "Lumogis can't use this address.";
    case "network":
      return "Lumogis couldn't reach it. Try again in a moment.";
    case "too_large":
      return "This calendar is too large to read by link.";
    default:
      return "Lumogis got no calendar from this address. Check it, or try again in a moment.";
  }
}

/** What to say when a request itself was refused. Server text is never shown. */
function refusal(e: unknown, provider: Provider): string {
  if (e instanceof ApiError) {
    if (e.code === "already_added") return "You already have this calendar in the list.";
    if (e.code === "not_found") return "That calendar is no longer there.";
    if (e.status === 429) return "Too many attempts. Wait a minute and try again.";
    if (e.code === "source_cap_reached") return "You've reached your source limit. Remove one, then try again.";
    if (e.code === "could_not_save") return "Lumogis couldn't save the calendar. Try again in a moment.";
    if (e.status === 422 && e.code) return problem(e.code, provider);
    if (e.status === 422) return "Something there is missing or too long. Check it and try again.";
  }
  return "That didn't work. Try again in a moment.";
}

export function AddCalendarPanel({
  onAdded,
  changing,
  onCancel,
}: {
  onAdded: (message: string) => void;
  /** The calendar that gets a new link or login; without it the form adds one. */
  changing?: { id: string; name: string };
  onCancel?: () => void;
}): JSX.Element {
  const { client } = useAuth();
  const id = useId();
  const [provider, setProvider] = useState<Provider>(PROVIDERS[0]);
  const [link, setLink] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [found, setFound] = useState<CalendarCheck | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  // An answer to what the fields held before a change is not about what they hold now.
  const version = useRef(0);
  // The form is below the list: bring it into view when a row opens it.
  const top = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!changing) return;
    top.current?.scrollIntoView?.({ block: "start" });
    top.current?.focus({ preventScroll: true });
  }, [changing]);

  const changed = () => {
    version.current += 1;
    setFound(null);
    setError(null);
  };

  const access = (): CalendarAccess =>
    provider.kind === "link"
      ? { kind: "link", link: link.trim() }
      : { kind: "login", base_url: provider.baseUrl ?? baseUrl.trim(), username: username.trim(), password };

  const complete =
    provider.kind === "link"
      ? isSecretEntered(link)
      : isSecretEntered(username) && isSecretEntered(password) && (provider.baseUrl ?? baseUrl).trim() !== "";

  const checkM = useMutation({
    mutationFn: (vars: { access: CalendarAccess; version: number }) => checkCalendar(client, vars.access),
    onSuccess: (res, vars) => {
      if (vars.version !== version.current) return;
      if (!res.ok) {
        setError(problem(res.error, provider));
        return;
      }
      setFound(res);
      setName(res.names[0]?.slice(0, 100) || provider.name);
    },
    onError: (e: unknown, vars) => {
      if (vars.version === version.current) setError(refusal(e, provider));
    },
  });

  const addM = useMutation({
    mutationFn: () => addCalendar(client, access(), (changing ? changing.name : name).trim().slice(0, 100), changing?.id),
    onSuccess: (res) => {
      setLink("");
      setBaseUrl("");
      setUsername("");
      setPassword("");
      setShow(false);
      changed();
      onAdded(
        changing
          ? "Calendar updated. Lumogis is reading it now."
          : res.replaced
          ? "Login updated. Lumogis is reading it now."
          : "Calendar added. Lumogis is reading it now.",
      );
    },
    onError: (e: unknown) => setError(refusal(e, provider)),
  });

  const busy = checkM.isPending || addM.isPending;

  const check = (e: FormEvent) => {
    e.preventDefault();
    if (!complete || busy) return;
    setFound(null);
    setError(null);
    checkM.mutate({ access: access(), version: version.current });
  };

  const secret = (label: string, value: string, set: (v: string) => void) => (
    <Field label={label}>
      {({ id: fieldId }) => (
        <div className="flex gap-2">
          <Input
            id={fieldId}
            type={show ? "text" : "password"}
            value={value}
            onChange={(e) => {
              set(e.target.value);
              changed();
            }}
            autoComplete="new-password"
            spellCheck={false}
          />
          <Button
            type="button"
            variant="outline"
            aria-label={show ? `Hide ${label.toLowerCase()}` : `Show ${label.toLowerCase()}`}
            onClick={() => setShow((s) => !s)}
          >
            {show ? "Hide" : "Show"}
          </Button>
        </div>
      )}
    </Field>
  );

  const text = (label: string, value: string, set: (v: string) => void) => (
    <Field label={label}>
      {({ id: fieldId }) => (
        <Input
          id={fieldId}
          value={value}
          onChange={(e) => {
            set(e.target.value);
            changed();
          }}
          autoComplete="off"
          spellCheck={false}
        />
      )}
    </Field>
  );

  return (
    <div ref={top} tabIndex={-1}>
    <PageSection
      title={changing ? `Change link or login for ${changing.name}` : "Add a calendar"}
      description={
        changing
          ? "The calendar keeps its name and appointments."
          : "Lumogis only reads it. It never changes your calendar."
      }
    >
      <form onSubmit={check} className="flex flex-col gap-4">
        <div className="flex flex-col gap-2">
          <p id={`${id}-where`} className="m-0 text-sm font-medium">
            Where is your calendar?
          </p>
          <RadioGroup
            aria-labelledby={`${id}-where`}
            value={provider.id}
            onValueChange={(v) => {
              const next = PROVIDERS.find((p) => p.id === v);
              if (!next) return;
              setProvider(next);
              setLink("");
              setBaseUrl("");
              setUsername("");
              setPassword("");
              setShow(false);
              changed();
            }}
          >
            {PROVIDERS.map((p) => (
              <div key={p.id} className="flex items-center gap-2">
                <RadioGroupItem id={`${id}-${p.id}`} value={p.id} />
                <Label htmlFor={`${id}-${p.id}`}>{p.label}</Label>
              </div>
            ))}
          </RadioGroup>
        </div>

        <ol className="m-0 flex list-decimal flex-col gap-1 pl-5 text-sm text-muted-foreground">
          {provider.steps.map((step) => (
            <li key={step} className="break-words">
              {step}
            </li>
          ))}
        </ol>

        {provider.kind === "link" ? (
          <>
            {secret("Private link", link, setLink)}
            <p className="m-0 text-xs text-muted-foreground">
              Treat this link like a password: whoever has it can read the calendar.
            </p>
          </>
        ) : (
          <>
            {provider.baseUrl ? null : text("Server address", baseUrl, setBaseUrl)}
            {text(provider.id === "icloud" ? "Apple Account email" : "Username", username, setUsername)}
            {secret(provider.id === "icloud" ? "App-specific password" : "Password", password, setPassword)}
          </>
        )}

        {error ? <FormError>{error}</FormError> : null}

        {found ? null : (
          <Button type="submit" className="self-start" disabled={!complete || busy}>
            {checkM.isPending ? "Checking…" : "Check"}
          </Button>
        )}
      </form>

      {found ? (
        <form
          className="mt-4 flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if ((changing || name.trim()) && !busy) addM.mutate();
          }}
        >
          <CheckResult found={found} />
          {changing ? null : (
            <Field label="Name">
              {({ id: fieldId }) => (
                <Input id={fieldId} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
              )}
            </Field>
          )}
          <Button type="submit" className="self-start" disabled={(!changing && !name.trim()) || busy}>
            {changing ? (addM.isPending ? "Saving…" : "Save") : addM.isPending ? "Adding…" : "Add calendar"}
          </Button>
        </form>
      ) : null}
      {changing ? (
        <Button type="button" variant="outline" className="mt-4" onClick={onCancel}>
          Cancel
        </Button>
      ) : null}
    </PageSection>
    </div>
  );
}

function CheckResult({ found }: { found: CalendarCheck }): JSX.Element {
  const title = found.names[0] ? `Found ${found.names[0]}.` : "Found the calendar.";
  return (
    <div role="status" className="flex flex-col gap-1 text-sm">
      <p className="m-0 font-medium break-words">{title}</p>
      {found.events.length === 0 ? (
        <p className="m-0 text-muted-foreground">Nothing in the next 14 days.</p>
      ) : (
        <>
          <p className="m-0 text-muted-foreground">Next:</p>
          <ul className="m-0 flex list-disc flex-col gap-0.5 pl-5">
            {found.events.map((event, i) => (
              <li key={i} className="break-words">
                {event.title}, {event.when}
              </li>
            ))}
          </ul>
        </>
      )}
      {found.unreadable > 0 ? (
        <p className="m-0 text-muted-foreground">Some events couldn't be read.</p>
      ) : null}
      {found.unencrypted ? (
        <p className="m-0 text-destructive">
          This address isn't encrypted (http), so others on the way can read your calendar. Use one that begins with
          https if there is one.
        </p>
      ) : null}
    </div>
  );
}
