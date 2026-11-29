// The WebSocket client against a scripted fake socket: handshake, heartbeat, close codes
// and backoff as docs/api/events.md defines them.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { DocumentEvent } from '../api/types';
import { BACKOFF_MS, backoffDelay, LiveSocket, liveSocketUrl, SILENCE_TIMEOUT_MS, STABLE_AFTER_MS, type LiveSocketState } from './ws';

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

  // Server side of the script.
  open() {
    this.readyState = WebSocket.OPEN;
    this.dispatchEvent(new Event('open'));
  }

  receive(message: object | string) {
    this.dispatchEvent(new MessageEvent('message', { data: typeof message === 'string' ? message : JSON.stringify(message) }));
  }

  drop(code: number, reason = '') {
    this.readyState = WebSocket.CLOSED;
    this.dispatchEvent(new CloseEvent('close', { code, reason }));
  }
}

const hello = { type: 'hello', protocol: 1, heartbeatSeconds: 25, at: '2026-11-23T11:00:00.000Z' };

function setup() {
  const sockets: FakeSocket[] = [];
  const events: DocumentEvent[] = [];
  const hellos: boolean[] = [];
  const userChanges: boolean[] = [];
  const states: LiveSocketState[] = [];
  const onUnauthorized = vi.fn();
  const live = new LiveSocket({
    url: 'ws://localhost/ws',
    createSocket: () => {
      const socket = new FakeSocket();
      sockets.push(socket);
      return socket as unknown as WebSocket;
    },
    onEvent: (event) => events.push(event),
    onHello: ({ reconnect, userChanged }) => {
      hellos.push(reconnect);
      userChanges.push(userChanged);
    },
    onUnauthorized,
    onStateChange: (state) => states.push(state),
    random: () => 0.5, // no jitter
  });
  const last = () => {
    const socket = sockets.at(-1);
    if (!socket) throw new Error('no socket');
    return socket;
  };
  return { live, sockets, events, hellos, userChanges, states, onUnauthorized, last };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('LiveSocket', () => {
  it('is open after hello and passes document events on', () => {
    const { live, last, events, hellos, states } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().receive({ type: 'document.created', id: 'a', status: 'RECEIVED', department: null, at: hello.at, version: 1 });

    expect(states).toEqual(['connecting', 'open']);
    expect(hellos).toEqual([false]);
    expect(events.map((event) => event.type)).toEqual(['document.created']);
    live.stop();
  });

  it('answers every ping with pong and ignores junk', () => {
    const { live, last, events } = setup();
    live.start();
    last().open();
    last().receive({ type: 'ping', at: hello.at });
    last().receive('not json');
    last().receive({ type: 'mystery' });

    expect(last().sent).toEqual(['{"type":"pong"}']);
    expect(events).toEqual([]);
    live.stop();
  });

  it('on 4401 ends the session and does not reconnect', () => {
    const { live, last, sockets, onUnauthorized, states } = setup();
    live.start();
    last().open();
    last().drop(4401);
    vi.advanceTimersByTime(60_000);

    expect(onUnauthorized).toHaveBeenCalledOnce();
    expect(sockets).toHaveLength(1);
    expect(states.at(-1)).toBe('closed');
  });

  it.each([1001, 1006, 1011, 1013, 4400, 4408])('reconnects with backoff after close %i, and hello then says reconnect', (code) => {
    const { live, last, sockets, hellos } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().drop(code);

    vi.advanceTimersByTime(BACKOFF_MS[0] - 1);
    expect(sockets).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(2);

    last().open();
    last().receive(hello);
    expect(hellos).toEqual([false, true]);
    live.stop();
  });

  it('a server close 1000 user_changed reconnects, and the next hello says the user changed', () => {
    const { live, last, sockets, userChanges } = setup();
    live.start();
    last().open();
    last().receive(hello);
    last().drop(1000, 'user_changed');
    vi.advanceTimersByTime(BACKOFF_MS[0]);
    expect(sockets).toHaveLength(2);

    last().open();
    last().receive(hello);
    last().drop(1006);
    vi.advanceTimersByTime(BACKOFF_MS[1]);
    last().open();
    last().receive(hello);
    expect(userChanges).toEqual([false, true, false]);
    live.stop();
  });

  it('backs off 1, 2, 4, 8, 16, then 30 s, and resets after a stable connection', () => {
    const { live, last, sockets } = setup();
    live.start();
    const delays: number[] = [];
    for (let i = 0; i < 7; i++) {
      const before = sockets.length;
      last().drop(1006);
      let waited = 0;
      while (sockets.length === before) {
        vi.advanceTimersByTime(500);
        waited += 500;
      }
      delays.push(waited);
    }
    expect(delays).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000]);

    last().open();
    vi.advanceTimersByTime(STABLE_AFTER_MS);
    last().drop(1006);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(9);
    live.stop();
  });

  it('reports "unavailable" after three failures before ever opening, and recovers', () => {
    const { live, last, states } = setup();
    live.start();
    last().drop(1006);
    vi.advanceTimersByTime(1000);
    last().drop(1006);
    vi.advanceTimersByTime(2000);
    expect(states.at(-1)).toBe('reconnecting');
    last().drop(1006);
    expect(states.at(-1)).toBe('unavailable');

    vi.advanceTimersByTime(4000);
    last().open();
    last().receive(hello);
    expect(states.at(-1)).toBe('open');
    live.stop();
  });

  it('treats 60 s of silence as a dead socket: closes it and reconnects', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().open();
    last().receive(hello);
    vi.advanceTimersByTime(SILENCE_TIMEOUT_MS - 1);
    expect(sockets[0]?.closedWith).toBeUndefined();

    vi.advanceTimersByTime(1);
    expect(sockets[0]?.closedWith).toBe(1000);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    live.stop();
  });

  it('waits for the browser to be online again', () => {
    const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    const { live, sockets, states, last } = setup();
    live.start();
    expect(sockets).toHaveLength(0);
    expect(states.at(-1)).toBe('offline');

    online.mockReturnValue(true);
    window.dispatchEvent(new Event('online'));
    expect(sockets).toHaveLength(1);
    last().open();
    live.stop();
  });

  it('stop() closes normally (1000) and nothing follows', () => {
    const { live, last, sockets } = setup();
    live.start();
    last().open();
    live.stop();
    last().drop(1000);
    vi.advanceTimersByTime(60_000);

    expect(sockets[0]?.closedWith).toBe(1000);
    expect(sockets).toHaveLength(1);
  });
});

describe('helpers', () => {
  it('jitters the delay by at most 20 %', () => {
    expect(backoffDelay(0, () => 0)).toBe(800);
    expect(backoffDelay(0, () => 1)).toBe(1200);
    expect(backoffDelay(99, () => 0.5)).toBe(30000);
  });

  it('builds the socket URL on the page origin', () => {
    expect(liveSocketUrl({ protocol: 'https:', host: 'panel.example:8443' } as Location)).toBe('wss://panel.example:8443/ws');
    expect(liveSocketUrl({ protocol: 'http:', host: '127.0.0.1:8090' } as Location)).toBe('ws://127.0.0.1:8090/ws');
  });
});
