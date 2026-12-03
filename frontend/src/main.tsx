import React, { lazy, Suspense, useCallback, useState } from "react";
import ReactDOM from "react-dom/client";
import { openPickersOnClick } from "./pickers";
import { registerServiceWorker } from "./lib/pwa";
import { returningDevice } from "./returning";
import "@fontsource/gloock/latin-400.css";
import "@fontsource-variable/schibsted-grotesk/wght.css";
import "@fontsource/fragment-mono/latin-400.css";
import "./styles.css";

openPickersOnClick();
registerServiceWorker();

const App = lazy(() => import("./App"));
const LandingShell = lazy(() => import("./features/landing-shell"));

function Root() {
  // A first visit to the home page needs only the landing page.
  const [landing, setLanding] = useState(
    () => window.location.pathname === "/" && !returningDevice(),
  );
  const openApp = useCallback(() => setLanding(false), []);
  return (
    <Suspense fallback={null}>
      {landing ? <LandingShell onLeave={openApp} /> : <App />}
    </Suspense>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
);
