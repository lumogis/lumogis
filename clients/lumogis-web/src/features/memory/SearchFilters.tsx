// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

import { SegmentedControl } from "../../components/SegmentedControl";
import type { Project } from "../../api/projects";
import { SEARCH_KINDS, type SearchKind } from "./searchFilters";

const EVERY_PROJECT = "all";

export interface SearchFiltersProps {
  kind: SearchKind;
  kinds: ReadonlyArray<SearchKind>;
  onKind(kind: SearchKind): void;
  projects: ReadonlyArray<Project>;
  projectId: string | null;
  onProject(projectId: string | null): void;
}

export function SearchFilters({ kind, kinds, onKind, projects, projectId, onProject }: SearchFiltersProps): JSX.Element {
  return (
    <div className="mb-4 flex min-w-0 flex-col items-start gap-2">
      <SegmentedControl
        ariaLabel="What to search"
        testId="search-kind-filter"
        // Seven choices wrap on a phone, so each is its own chip rather than one joined bar.
        className="max-w-full flex-wrap gap-1 [&>button]:rounded-lg! [&>button]:border-l!"
        value={kind}
        onChange={(v) => onKind(v as SearchKind)}
        options={SEARCH_KINDS.filter((k) => kinds.includes(k.value))}
      />
      {projects.length > 0 || projectId !== null ? (
        <Select
          value={projectId ?? EVERY_PROJECT}
          onValueChange={(v) => onProject(v === null || v === EVERY_PROJECT ? null : String(v))}
        >
          <SelectTrigger aria-label="Project" className="w-full max-w-xs">
            <SelectValue>
              {(v: string | null) =>
                v === EVERY_PROJECT ? "All projects" : (projects.find((p) => p.project_id === v)?.name ?? "Project")
              }
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={EVERY_PROJECT}>All projects</SelectItem>
            {projects.map((p) => (
              <SelectItem key={p.project_id} value={p.project_id}>
                {p.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : null}
    </div>
  );
}
