import { useEffect } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, useLocation } from "react-router-dom";
import { api, queryClient } from "../api/runtime";
import { Landing } from "./landing";

/** Hands over to the full app as soon as the visitor leaves the landing page. */
function Watch({ onLeave }: { onLeave: () => void }) {
  const location = useLocation();
  useEffect(() => {
    if (location.pathname !== "/") onLeave();
  }, [location.pathname, onLeave]);
  return null;
}

/** The landing page on its own, so a first visit does not download the workspace. */
export default function LandingShell({ onLeave }: { onLeave: () => void }) {
  useEffect(() => {
    // Someone already signed in (for example before this device was remembered).
    let active = true;
    void api
      .GET("/api/v1/auth/me")
      .then((reply) => {
        if (active && reply.response.ok) onLeave();
      })
      .catch(() => {
        /* Offline or timed out; visitor stays on landing page. */
      });
    return () => {
      active = false;
    };
  }, [onLeave]);
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Watch onLeave={onLeave} />
        <Landing />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
