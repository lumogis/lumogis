// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { initTheme } from "./design/theme";
import { initSidebarCollapsed } from "./design/sidebarCollapse";
import { startInstallCapture } from "./pwa/install/installStore";
import { registerLumogisServiceWorker } from "./pwa/registerServiceWorker";
import "./design/ui.css";

initTheme();
initSidebarCollapsed();
registerLumogisServiceWorker();
// LUM-988: `beforeinstallprompt` fires once, early; keep it for the Install buttons.
startInstallCapture();

const container = document.getElementById("root");
if (!container) throw new Error("Lumogis Web: missing #root element in index.html");

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
