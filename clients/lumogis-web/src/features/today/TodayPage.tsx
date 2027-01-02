// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// `/today` (LUM-950): everything the morning message names, in full, and after it what is new
// this week. Each part loads on its own; an empty one is not shown. Titles and names are shown
// as plain text only.

import { Sun } from "lucide-react";
import { type ReactNode } from "react";
import { Link } from "react-router-dom";

import { EmptyState } from "@/components/page/EmptyState";
import { ErrorState } from "@/components/page/ErrorState";
import { LoadingPlaceholder, SkeletonText } from "@/components/page/LoadingState";
import { PageHeader } from "@/components/page/PageHeader";
import { RowList } from "@/components/page/RowList";
import { help } from "@/copy/help";
import { pageDocs } from "@/copy/helpDocs";

import { useNewThisWeek, useToday, useTodayAppointments, useTodayHouse, type TodayNeed } from "../../api/today";
import { ReminderRow } from "../reminders/ReminderRow";
import { NewThisWeek } from "./NewThisWeek";

function Section({ title, children }: { title: string; children: ReactNode }): JSX.Element {
  return (
    <section className="mb-6" aria-label={title}>
      <h2 className="m-0 mb-2 text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Line({ title, detail }: { title: string; detail: Array<string | null | undefined> }): JSX.Element {
  const second = detail.filter(Boolean).join(" · ");
  return (
    <li className="px-4 py-3">
      <p className="m-0 text-sm font-medium break-words">{title}</p>
      {second ? <p className="m-0 text-xs text-muted-foreground break-words">{second}</p> : null}
    </li>
  );
}

const Note = ({ children }: { children: ReactNode }): JSX.Element => (
  <p className="m-0 mb-2 text-sm text-muted-foreground">{children}</p>
);

function needTitle({ kind, name, words }: TodayNeed): string {
  if (kind === "bins") return `Bins ${words}: ${name}`;
  if (kind === "battery") return `${name}: battery ${words}`;
  return `${name}: ${words}`;
}

/** The loading and error line of one part; `children` once there is something to read. */
function Part<T>({
  title,
  query,
  failed,
  retry,
  children,
}: {
  title: string;
  query: { data: T | undefined; isPending: boolean; isError: boolean; refetch(): unknown };
  failed: string;
  retry?: boolean;
  children(data: T): ReactNode;
}): JSX.Element | null {
  if (query.data !== undefined) return <>{children(query.data)}</>;
  return (
    <Section title={title}>
      {query.isError ? (
        <ErrorState message={failed} onRetry={retry ? () => void query.refetch() : undefined} doctorHint={false} />
      ) : (
        <LoadingPlaceholder label={`Loading ${title.toLowerCase()}`}>
          <SkeletonText />
        </LoadingPlaceholder>
      )}
    </Section>
  );
}

export function TodayPage(): JSX.Element {
  const appointments = useTodayAppointments();
  const day = useToday();
  const house = useTodayHouse();
  const fresh = useNewThisWeek();

  const nothing =
    appointments.data !== undefined &&
    appointments.data.items.length === 0 &&
    !appointments.data.incomplete &&
    day.data !== undefined &&
    day.data.reminders.length === 0 &&
    day.data.email != null &&
    day.data.email.count === 0 &&
    house.data !== undefined &&
    house.data.items.length === 0 &&
    !house.data.incomplete;

  return (
    <section>
      <PageHeader title="Today" description={help.today.page} info={help.today.about} docs={pageDocs("today")} />
      {appointments.data && !appointments.data.connected ? (
        <Note>
          No calendar yet. <Link className="text-accent-text underline underline-offset-2" to="/settings/calendar">Add one in Settings, Calendar</Link>
        </Note>
      ) : null}
      <Part title="Appointments" query={appointments} failed="Lumogis couldn't read your calendars just now." retry>
        {({ items, incomplete }) =>
          items.length === 0 && !incomplete ? null : (
            <Section title="Appointments">
              {incomplete ? <Note>One of your calendars couldn&apos;t be read.</Note> : null}
              {items.length > 0 ? (
                <RowList>
                  {items.map((a, i) => (
                    <Line key={i} title={a.title} detail={[a.all_day ? "All day" : a.time, a.location]} />
                  ))}
                </RowList>
              ) : null}
            </Section>
          )
        }
      </Part>
      <Part title="Reminders" query={day} failed="Lumogis couldn't load your reminders." retry>
        {({ reminders }) =>
          reminders.length === 0 ? null : (
            <Section title="Reminders">
              <RowList>
                {reminders.map((r) => (
                  <ReminderRow key={r.id} reminder={r} />
                ))}
              </RowList>
            </Section>
          )
        }
      </Part>
      <Part title="Email" query={day} failed="Lumogis couldn't read your email just now.">
        {({ email }) => {
          if (email && email.count === 0) return null;
          return (
            <Section title="Email">
              {email ? (
                <>
                  <Note>
                    {email.count === 1 ? "1 email needs you." : `${email.count} emails need you.`}{" "}
                    <Link className="text-accent-text underline underline-offset-2" to="/email">Open email</Link>
                  </Note>
                  <RowList>
                    {email.items.map((m) => (
                      <Line key={m.id} title={m.title} detail={[m.sender, m.when]} />
                    ))}
                  </RowList>
                </>
              ) : (
                <Note>Lumogis couldn&apos;t read your email just now.</Note>
              )}
            </Section>
          );
        }}
      </Part>
      <Part title="House" query={house} failed="The house couldn't be read just now." retry>
        {({ items, incomplete }) =>
          items.length === 0 && !incomplete ? null : (
            <Section title="House">
              {incomplete ? <Note>Something may be missing.</Note> : null}
              {items.length > 0 ? (
                <RowList>
                  {items.map((n, i) => (
                    <Line key={i} title={needTitle(n)} detail={[n.room, n.since ? `since ${n.since}` : null]} />
                  ))}
                </RowList>
              ) : null}
            </Section>
          )
        }
      </Part>
      {nothing ? <EmptyState title="Nothing for today" icon={<Sun aria-hidden="true" />} /> : null}
      {/* Not about today, so `nothing` does not depend on it. */}
      <Part title="New this week" query={fresh} failed="Lumogis couldn't load what is new." retry>
        {(data) =>
          data.total === 0 ? null : (
            <Section title="New this week">
              <NewThisWeek data={data} />
            </Section>
          )
        }
      </Part>
    </section>
  );
}
