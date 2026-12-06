import React from "react";
import { createRoot } from "react-dom/client";

import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary.tsx";
import { OfflineBanner } from "./components/OfflineBanner.tsx";
import { ToastProvider } from "./components/Toast.tsx";
import { AuthProvider } from "./hooks/useAuth.tsx";
import { installChunkErrorReload } from "./services/chunkReload.ts";
import { installClientLogShipper } from "./services/clientLogShipper.ts";
import { installGlobalErrorHandlers } from "./services/errorReporting.ts";
import { installWebVitals } from "./services/metrics.ts";
import "./index.css";

// Order matters: error / web-vitals handlers register their per-event
// callbacks first, then the shipper plugs into the sinks they exposed.
installGlobalErrorHandlers();
installWebVitals();
installClientLogShipper();
// Auto-recover stale lazy chunks after a deploy (reload to the fresh graph).
installChunkErrorReload();

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Could not find root element to mount to");
}

const root = createRoot(rootElement);
root.render(
  <React.StrictMode>
    <ErrorBoundary>
      <ToastProvider>
        <AuthProvider>
          <OfflineBanner />
          <App />
        </AuthProvider>
      </ToastProvider>
    </ErrorBoundary>
  </React.StrictMode>,
);
