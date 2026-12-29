// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Member-facing words for projects (LUM-1040). The boundary is "chat memory": what a chat
// remembers from your other chats. Never "memory" alone, which reads as What Lumogis knows.

export const PROJECTS_HEADING = "Projects";
export const NEW_PROJECT = "New project";
export const NEW_CHAT_IN_PROJECT = "New chat in this project";
export const MOVE_TO_PROJECT = "Move to project…";
export const NO_PROJECT = "No project";
export const ALL_PROJECTS = "All projects";
export const SHARED_MARK = "Shared";

export const PROJECT_INTRO =
  "A project keeps its chats together with its own files and instructions. Its chats only remember each other.";

export const SHARE_SWITCH_LABEL = "Share with the household";
export const SHARE_OFF_WARNING =
  "Other members' chats leave the project, and what they said can come up in their other chats.";
export const DELETE_PROJECT = "Delete project";
export const DELETE_WARNING =
  "Its chats and files stay. Chats move out of the project, and what they said can come up in your other chats again.";

export const INSTRUCTIONS_LABEL = "Instructions";
export const INSTRUCTIONS_HINT = "Lumogis follows these in every chat in this project.";
export const FILES_HEADING = "Files";
export const ADD_FROM_LIBRARY = "Add from your Library";
export const FILE_GONE_OWNER = "No longer available";
export const FILE_GONE_OTHER = "A file you cannot open";
export const FILE_NOT_SHARED = "Only you can read this file. Share it in the Library so the household can.";
export const CHATS_HEADING = "Chats";
export const SEARCH_PROJECT_LINK = "Search this project's files and chats";
export const NO_CHATS = "No chats in this project's list.";
export const PROJECT_UNAVAILABLE = "This project is not available.";

export const LIBRARY_PICKER_TITLE = "From your Library";
export const LIBRARY_PICKER_SEARCH = "Search your Library";
export const LIBRARY_PICKER_EMPTY = "No Library documents match";
export const LIBRARY_PICKER_ERROR = "Your Library couldn't be loaded right now.";

export const SEARCH_PROJECT_PLACEHOLDER = "Search this project's chats…";

export const PROJECT_ERRORS: Record<string, string> = {
  too_many_projects: "You have 100 projects, the most there can be. Delete one to make another.",
  too_many_files: "A project holds up to 20 files. Remove one to add another.",
  already_in_project: "That file is already in this project.",
  document_not_indexed: "That document has not been read yet. Try again in a moment.",
  document_not_found: "That document is not in your Library.",
  project_not_found: PROJECT_UNAVAILABLE,
  not_project_owner: "Only the person who made this project can change it.",
  invalid_name: "Give the project a name of up to 80 characters.",
  invalid_instructions: "Instructions can be up to 2,000 characters.",
};
