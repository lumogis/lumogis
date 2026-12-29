// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { Panel } from "./Panel";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Panel />
  </StrictMode>,
);
