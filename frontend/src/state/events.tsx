import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { StudioEventsSocket } from "../api/eventsSocket";
import type { StudioEvent, StudioEventType } from "../api";
import { sessionCheckFor, useStudioDeps } from "./StudioContext";

type Listener = (event: StudioEvent | { type: "resync" }) => void;

interface EventsContextValue {
  connected: boolean;
  /** `true` once the socket has dropped and not yet come back. */
  disconnected: boolean;
  retryNow: () => void;
}

const EventsContext = createContext<EventsContextValue | null>(null);
const SubscribeContext = createContext<((listener: Listener) => () => void) | null>(null);

/**
 * Owns the single `/api/studio/events` socket. A 4401/4403 close ends the browser session (full
 * page notice); any other drop shows the offline indicator until it reconnects.
 */
export function EventsProvider({ children }: { children: ReactNode }) {
  const { api, createSocket, session } = useStudioDeps();
  const listeners = useRef(new Set<Listener>());
  const [status, setStatus] = useState({ connected: false, disconnected: false });
  const socketRef = useRef<StudioEventsSocket | null>(null);

  useEffect(() => {
    let wasConnected = false;
    const emit: Listener = (event) => {
      for (const listener of listeners.current) listener(event);
    };
    const socket = new StudioEventsSocket(
      {
        onEvent: emit,
        // Every open, the first included: the lists subscribed by then were fetched before the
        // socket listened, so a change in between was never announced. Later subscribers fetch
        // after the open and miss nothing.
        onResync: () => emit({ type: "resync" }),
        onConnectionChange: (connected, socketStatus) => {
          if (connected) {
            wasConnected = true;
            setStatus({ connected: true, disconnected: false });
            return;
          }
          if (socketStatus !== "waiting") return;
          setStatus({ connected: false, disconnected: wasConnected });
        },
        onSessionEnd: (reason) => session.expire(reason),
      },
      { createSocket, checkSession: sessionCheckFor(api) },
    );
    socketRef.current = socket;
    socket.start();
    return () => {
      socket.stop();
      socketRef.current = null;
    };
  }, [api, createSocket, session]);

  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener);
    return () => {
      listeners.current.delete(listener);
    };
  }, []);
  const retryNow = useCallback(() => socketRef.current?.retryNow(), []);

  const value = useMemo<EventsContextValue>(
    () => ({ ...status, retryNow }),
    [status, retryNow],
  );

  return (
    <EventsContext.Provider value={value}>
      <SubscribeContext.Provider value={subscribe}>{children}</SubscribeContext.Provider>
    </EventsContext.Provider>
  );
}

export function useEventsConnection(): EventsContextValue {
  const context = useContext(EventsContext);
  if (!context) throw new Error("useEventsConnection must be used inside EventsProvider");
  return context;
}

/**
 * Calls `onChange` when one of `types` arrives, and with `null` whenever the socket opens (events
 * may have been missed before). The callback may change between renders without resubscribing.
 */
export function useStudioEvents(types: readonly StudioEventType[], onChange: (event: StudioEvent | null) => void): void {
  const subscribe = useContext(SubscribeContext);
  if (!subscribe) throw new Error("useStudioEvents must be used inside EventsProvider");
  const callback = useRef(onChange);
  useEffect(() => {
    callback.current = onChange;
  });
  const key = types.join(",");
  useEffect(() => {
    const wanted = new Set(key.split(","));
    return subscribe((event) => {
      if (event.type === "resync") callback.current(null);
      else if (wanted.has(event.type)) callback.current(event);
    });
  }, [subscribe, key]);
}
