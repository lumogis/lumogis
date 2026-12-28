// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";

import { useAuth } from "../../auth/AuthProvider";
import { ErrorAlert } from "../../components/page/ErrorAlert";
import { PageSection } from "../../components/page/PageSection";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Button } from "../../components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../../components/ui/collapsible";
import { useExportDownload } from "./useExportDownload";

interface SectionSummary {
  name: string;
  kind: string;
  row_count: number;
}

export function MeExportView(): JSX.Element {
  const { client } = useAuth();
  const { started, pending, error, download } = useExportDownload();

  const inv = useQuery({
    queryKey: ["me", "data-inventory"],
    queryFn: () => client.getJson<SectionSummary[]>("/api/v1/me/data-inventory"),
  });

  return (
    <PageSection
      title="Download my data"
      description="Download a ZIP file with a copy of what Lumogis holds for you: your notes, documents with their original files, mail summaries, settings and more. The README.txt inside says what is where."
    >
      <div className="flex flex-col gap-3">
        <div>
          <Button type="button" disabled={pending} onClick={() => void download()}>
            Download ZIP
          </Button>
        </div>
        <ErrorAlert error={error} />
        {started ? (
          <Alert role="status">
            <AlertDescription>Download started.</AlertDescription>
          </Alert>
        ) : null}
        {inv.isSuccess ? (
          <Collapsible>
            <CollapsibleTrigger
              render={<Button type="button" variant="ghost" size="sm" className="-ml-2 group/trigger" />}
            >
              <ChevronDown
                aria-hidden="true"
                className="transition-transform group-aria-expanded/trigger:rotate-180"
              />
              What&apos;s included
            </CollapsibleTrigger>
            <CollapsibleContent keepMounted className="pt-2">
              <ul role="list" className="m-0 list-none p-0 text-sm">
                {inv.data.map((s) => (
                  <li key={s.name}>
                    {s.name} ({s.kind}): {s.row_count}
                  </li>
                ))}
              </ul>
            </CollapsibleContent>
          </Collapsible>
        ) : null}
      </div>
    </PageSection>
  );
}
