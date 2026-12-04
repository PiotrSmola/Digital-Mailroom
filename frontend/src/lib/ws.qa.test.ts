// QA: the WebSocket client, beyond ws.test.ts: jitter bounds, heartbeat edge cases, offline
// handling, the "unavailable" counter and restart behaviour (docs/api/events.md).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { DocumentEvent } from '../api/types';
import {
  BACKOFF_MS,
  backoffDelay,
  JITTER,
  LiveSocket,
  liveSocketUrl,
  SILENCE_TIMEOUT_MS,
  STABLE_AFTER_MS,
  UNAVAILABLE_AFTER,
  type LiveSocketState,
} from './ws';

class FakeSocket extends EventTarget {
  readyState: number = WebSocket.CONNECTING;
  sent: string[] = [];
  closedWith: number | undefined;

  send(data: string) {
    this.sent.push(data);
  }

  close(code = 1000) {
    this.closedWith = code;
    this.readyState = WebSocket.CLOSED;
  }

  open() {
    this.readyState = WebSocket.OPEN;
    this.dispatchEvent(new Event('open'));
  }

  receive(message: object | string) {
    this.dispatchEvent(new MessageEvent('message', { data: typeof message === 'string' ? message : JSON.stringify(message) }));
  }

  drop(code: number) {
    this.readyState = WebSocket.CLOSED;
    this.dispatchEvent(new CloseEvent('close', { code }));
  }
}

const hello = { type: 'hello', protocol: 1, heartbeatSeconds: 25, at: '2026-11-23T11:00:00.000Z' };
const event: DocumentEvent = {
  type: 'document.status_changed',
  id: 'b8443dbf-8dfc-5252-ae74-b357d30d5f00',
  status: 'APPROVED',
  department: 'accounting',
  at: '2026-11-23T09:41:07.172Z',
  version: 5,
  assignmentVersion: 1,
};

function setup({ createSocket }: { createSocket?: () => WebSocket } = {}) {
  const sockets: FakeSocket[] = [];
  const events: DocumentEvent[] = [];
  const hellos: boolean[] = [];
  const states: LiveSocketState[] = [];
  const logs: string[] = [];
  const onUnauthorized = vi.fn();
  const live = new LiveSocket({
    url: 'ws://localhost/ws',
    createSocket:
      createSocket ??
      (() => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket as unknown as WebSocket;
      }),
    onEvent: (received) => events.push(received),
    onHello: ({ reconnect }) => hellos.push(reconnect),
    onUnauthorized,
    onStateChange: (state) => states.push(state),
    log: (message) => logs.push(message),
    random: () => 0.5,
  });
  const last = () => {
    const socket = sockets.at(-1);
    if (!socket) throw new Error('no socket');
    return socket;
  };
  return { live, sockets, events, hellos, states, logs, onUnauthorized, last };
}

function setOnline(value: boolean) {
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(value);
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('backoff and jitter', () => {
  it('stays within +-20 % at both extremes of the random source, for every step', () => {
    BACKOFF_MS.forEach((base, attempt) => {
      expect(backoffDelay(attempt, () => 0)).toBe(Math.round(base * (1 - JITTER)));
      expect(backoffDelay(attempt, () => 1)).toBe(Math.round(base * (1 + JITTER)));
      expect(backoffDelay(attempt, () => 0.5)).toBe(base);
    });
  });

  it('the last delay repeats for any later attempt', () => {
    expect(backoffDelay(6, () => 0.5)).toBe(30_000);
    expect(backoffDelay(1000, () => 0.5)).toBe(30_000);
  });

  it('with real Math.random every delay stays inside the band', () => {
    for (let i = 0; i < 200; i++) {
      const delay = backoffDelay(i % 8);
      const base = BACKOFF_MS[Math.min(i % 8, BACKOFF_MS.length - 1)] ?? 30_000;
      expect(delay).toBeGreaterThanOrEqual(Math.round(base * 0.8));
      expect(delay).toBeLessThanOrEqual(Math.round(base * 1.2));
    }
  });

  it('a connection that dropped before the 30 s mark does not reset the backoff', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().drop(1006); // attempt 0 -> 1 s
    vi.advanceTimersByTime(1000);
    last().open();
    vi.advanceTimersByTime(STABLE_AFTER_MS - 1);
    last().drop(1006); // next delay must be 2 s, not 1 s
    vi.advanceTimersByTime(1999);
    expect(sockets).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(3);
    live.stop();
  });

  it('uses the injected random source for the jitter of a real reconnect', () => {
    const sockets: FakeSocket[] = [];
    const live = new LiveSocket({
      url: 'ws://localhost/ws',
      createSocket: () => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket as unknown as WebSocket;
      },
      onEvent: () => undefined,
      onUnauthorized: () => undefined,
      random: () => 1,
    });
    live.start();
    sockets[0]?.drop(1006);
    vi.advanceTimersByTime(1199);
    expect(sockets).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(2);
    live.stop();
  });
});

describe('heartbeat', () => {
  it('any message (event or ping) postpones the silence timeout', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().open();
    last().receive(hello);
    vi.advanceTimersByTime(SILENCE_TIMEOUT_MS - 1000);
    last().receive({ type: 'ping', at: hello.at });
    vi.advanceTimersByTime(SILENCE_TIMEOUT_MS - 1000);
    last().receive(event);
    vi.advanceTimersByTime(SILENCE_TIMEOUT_MS - 1000);
    expect(sockets).toHaveLength(1);

    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(1); // the reconnect waits for its backoff
    expect(last().closedWith).toBe(1000);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    live.stop();
  });

  it('answers a ping with exactly one pong frame, and only a pong (never JSON with extras)', () => {
    const { live, last } = setup();
    live.start();
    last().open();
    last().receive({ type: 'ping', at: hello.at });
    last().receive({ type: 'ping', at: hello.at });

    expect(last().sent).toEqual(['{"type":"pong"}', '{"type":"pong"}']);
    live.stop();
  });

  it('after a silence timeout the state is reconnecting and the next hello says reconnect', () => {
    const { live, last, states, hellos } = setup();
    live.start();
    last().open();
    last().receive(hello);
    vi.advanceTimersByTime(SILENCE_TIMEOUT_MS);
    expect(states.at(-1)).toBe('reconnecting');

    vi.advanceTimersByTime(1000);
    last().open();
    last().receive(hello);
    expect(hellos).toEqual([false, true]);
    expect(states.at(-1)).toBe('open');
    live.stop();
  });

  it('a late close event of the socket abandoned by the silence timeout does not cause a second reconnect', () => {
    const { live, last, sockets } = setup();
    live.start();
    const first = last();
    first.open();
    vi.advanceTimersByTime(SILENCE_TIMEOUT_MS);
    first.drop(1006);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    vi.advanceTimersByTime(30_000);
    expect(sockets).toHaveLength(2);
    live.stop();
  });

  it('junk is ignored: not JSON, JSON without a type, binary frames, null', () => {
    const { live, last, events, logs, onUnauthorized } = setup();
    live.start();
    last().open();
    last().receive('not json');
    last().receive('null');
    last().receive('[]');
    last().receive('{"id":"x"}');
    last().dispatchEvent(new MessageEvent('message', { data: new ArrayBuffer(4) }));

    expect(events).toEqual([]);
    expect(logs).toEqual([]);
    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(last().sent).toEqual([]);
    live.stop();
  });

  it('an unknown message type is logged, not forwarded', () => {
    const { live, last, events, logs } = setup();
    live.start();
    last().open();
    last().receive({ type: 'document.archived', id: 'x' });

    expect(events).toEqual([]);
    expect(logs).toEqual(['live socket: unknown message']);
    live.stop();
  });

  it('forwards the three document events and nothing else to onEvent', () => {
    const { live, last, events } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().receive({ ...event, type: 'document.created', status: 'RECEIVED', department: null, version: 1 });
    last().receive(event);
    last().receive({ type: 'document.removed', id: event.id, at: event.at, version: 6, assignmentVersion: 1 });
    last().receive({ type: 'pong' });

    expect(events.map((received) => received.type)).toEqual(['document.created', 'document.status_changed', 'document.removed']);
    live.stop();
  });
});

describe('offline handling', () => {
  it('starting while the browser is offline opens no socket and waits for the online event', () => {
    setOnline(false);
    const { live, sockets, states } = setup();
    live.start();

    expect(sockets).toHaveLength(0);
    expect(live.currentState).toBe('offline');
    expect(states).toEqual(['connecting', 'offline']);

    setOnline(true);
    window.dispatchEvent(new Event('online'));
    expect(sockets).toHaveLength(1);
    sockets[0]?.open();
    sockets[0]?.receive(hello);
    expect(live.currentState).toBe('open');
    live.stop();
  });

  it('a reconnect that comes due while offline waits for the online event instead of retrying', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().drop(1006);
    setOnline(false);
    vi.advanceTimersByTime(60_000);

    expect(sockets).toHaveLength(1);
    expect(live.currentState).toBe('offline');

    setOnline(true);
    window.dispatchEvent(new Event('online'));
    expect(sockets).toHaveLength(2);
    live.stop();
  });

  it('the online event does nothing unless the client was waiting for it', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().open();
    window.dispatchEvent(new Event('online'));
    last().drop(1006);
    window.dispatchEvent(new Event('online')); // reconnecting: the timer decides
    expect(sockets).toHaveLength(1);
    live.stop();
    window.dispatchEvent(new Event('online'));
    expect(sockets).toHaveLength(1);
  });

  it('stop() while offline removes the online listener: coming back does not reopen a socket', () => {
    setOnline(false);
    const { live, sockets } = setup();
    live.start();
    live.stop();
    setOnline(true);
    window.dispatchEvent(new Event('online'));

    expect(sockets).toHaveLength(0);
    expect(live.currentState).toBe('closed');
  });

  it('the post-hello message after coming back online is a reconnect hello', () => {
    const { live, last, hellos } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().drop(1006);
    setOnline(false);
    vi.advanceTimersByTime(1000);
    setOnline(true);
    window.dispatchEvent(new Event('online'));
    last().open();
    last().receive(hello);

    expect(hellos).toEqual([false, true]);
    live.stop();
  });

  it('being offline is not counted as failed attempts (no "unavailable" notice)', () => {
    setOnline(false);
    const { live, states } = setup();
    live.start();
    vi.advanceTimersByTime(10 * 60_000);

    expect(states).not.toContain('unavailable');
    live.stop();
  });
});

describe('the "live updates unavailable" notice', () => {
  it('appears on exactly the third failure before ever opening', () => {
    expect(UNAVAILABLE_AFTER).toBe(3);
    const { live, last, states } = setup();
    live.start();
    for (const wait of [1000, 2000]) {
      last().drop(1006);
      expect(states.at(-1)).toBe('reconnecting');
      vi.advanceTimersByTime(wait);
    }
    last().drop(1006);
    expect(states.at(-1)).toBe('unavailable');
    live.stop();
  });

  it('keeps retrying while unavailable, with the capped backoff', () => {
    const { live, last, sockets } = setup();
    live.start();
    for (let i = 0; i < 10; i++) {
      last().drop(1006);
      vi.advanceTimersByTime(31_000);
    }
    expect(sockets).toHaveLength(11);
    expect(live.currentState).toBe('unavailable');
    live.stop();
  });

  it('is not triggered by drops of connections that did open', () => {
    const { live, last, states } = setup();
    live.start();
    for (let i = 0; i < 6; i++) {
      last().open();
      last().drop(1006);
      vi.advanceTimersByTime(30_000);
    }
    expect(states).not.toContain('unavailable');
    live.stop();
  });

  it('an open in between resets the count of failures', () => {
    const { live, last, states } = setup();
    live.start();
    last().drop(1006);
    vi.advanceTimersByTime(1000);
    last().drop(1006);
    vi.advanceTimersByTime(2000);
    last().open();
    last().drop(1006);
    vi.advanceTimersByTime(4000);
    last().drop(1006);
    vi.advanceTimersByTime(8000);
    last().drop(1006);
    expect(states).not.toContain('unavailable');
    live.stop();
  });

  it('a socket that cannot even be created counts as a failed attempt', () => {
    const create = vi.fn(() => {
      throw new Error('SecurityError');
    });
    const { live, states, logs } = setup({ createSocket: create });
    live.start();
    vi.advanceTimersByTime(1000);
    vi.advanceTimersByTime(2000);

    expect(create).toHaveBeenCalledTimes(3);
    expect(states.at(-1)).toBe('unavailable');
    expect(logs[0]).toBe('live socket: could not be created');
    live.stop();
  });

  it('the state is open again after a hello, whatever came before', () => {
    const { live, last, states } = setup();
    live.start();
    for (const wait of [1000, 2000, 4000]) {
      last().drop(1006);
      vi.advanceTimersByTime(wait);
    }
    last().open();
    last().receive(hello);
    expect(states.at(-1)).toBe('open');
    live.stop();
  });
});

describe('4401 and restarts', () => {
  it('4401 before the socket ever opened still ends the session once, without a reconnect', () => {
    const { live, last, sockets, onUnauthorized } = setup();
    live.start();
    last().drop(4401);
    vi.advanceTimersByTime(5 * 60_000);

    expect(onUnauthorized).toHaveBeenCalledOnce();
    expect(sockets).toHaveLength(1);
    expect(live.currentState).toBe('closed');
  });

  it('a normal close by the server (1000) is reconnected (the panel needs its socket while signed in)', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().open();
    last().drop(1000);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    live.stop();
  });

  it('after stop(), late messages and closes of the old socket change nothing', () => {
    const { live, last, events, sockets } = setup();
    live.start();
    const old = last();
    old.open();
    live.stop();
    old.receive(event);
    old.drop(1006);
    vi.advanceTimersByTime(60_000);

    expect(events).toEqual([]);
    expect(sockets).toHaveLength(1);
    expect(old.closedWith).toBe(1000);
  });

  it('start() after stop() begins afresh: first hello is not a reconnect, backoff restarts', () => {
    const { live, last, hellos, sockets } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().drop(1006);
    vi.advanceTimersByTime(1000);
    last().drop(1006);
    live.stop();

    live.start();
    expect(sockets).toHaveLength(3);
    last().open();
    last().receive(hello);
    expect(hellos).toEqual([false, false]);
    last().drop(1006);
    vi.advanceTimersByTime(999);
    expect(sockets).toHaveLength(3);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(4);
    live.stop();
  });

  it('start() twice does not open two sockets', () => {
    const { live, sockets } = setup();
    live.start();
    live.start();
    expect(sockets).toHaveLength(1);
    live.stop();
  });

  it('stop() twice, and stop() before start(), are harmless', () => {
    const { live, states } = setup();
    live.stop();
    live.start();
    live.stop();
    live.stop();
    expect(states.filter((state) => state === 'closed').length).toBeGreaterThanOrEqual(1);
    expect(live.currentState).toBe('closed');
  });

  it('stop() closes a socket that is still connecting', () => {
    const { live, last } = setup();
    live.start();
    const pending = last();
    live.stop();
    expect(pending.closedWith).toBe(1000);
  });
});

describe('liveSocketUrl', () => {
  const location = (protocol: string, host: string) => ({ protocol, host }) as Location;

  it('uses ws: on http: and wss: on https:, with the page host and port', () => {
    expect(liveSocketUrl(location('http:', 'localhost:8080'))).toBe('ws://localhost:8080/ws');
    expect(liveSocketUrl(location('https:', 'panel.example.pl'))).toBe('wss://panel.example.pl/ws');
  });
});
