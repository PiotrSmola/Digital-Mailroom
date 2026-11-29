// "The session ended" signal. Any `401 not_authenticated` (REST or GraphQL) and the
// WebSocket close 4401 end the session (docs/api/README.md, Authentication, step 4); the
// AuthProvider listens, clears the cached user and data and the route guard shows the
// login screen with the current URL as the return path.

type Listener = () => void;

const listeners = new Set<Listener>();

export function onSessionExpired(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function notifySessionExpired(): void {
  for (const listener of [...listeners]) listener();
}
