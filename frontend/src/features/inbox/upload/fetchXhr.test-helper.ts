// Tests only. jsdom's XMLHttpRequest cannot send the FormData of the test setup (Node's),
// so the inbox's upload (which needs XHR for progress) would not reach the mock API in
// Vitest. This stand-in implements the part of XHR that `uploadFile` uses on top of
// `fetch`, which MSW serves: the request goes to the real mock handlers, and the upload
// reports one progress step before the answer.
type Listener = (event: { lengthComputable: boolean; loaded: number; total: number }) => void;

export class FetchXhr {
  status = 0;
  responseText = '';
  readonly upload = {
    listeners: [] as Listener[],
    addEventListener(type: string, listener: Listener) {
      if (type === 'progress') this.listeners.push(listener);
    },
  };
  private method = 'GET';
  private url = '';
  private readonly headers = new Headers();
  private readonly listeners = new Map<string, (() => void)[]>();
  private readonly controller = new AbortController();

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string): void {
    this.headers.set(name, value);
  }

  addEventListener(type: string, listener: () => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  abort(): void {
    this.controller.abort();
  }

  send(body: FormData): void {
    const emit = (type: string) => {
      for (const listener of this.listeners.get(type) ?? []) listener();
    };
    for (const listener of this.upload.listeners) listener({ lengthComputable: true, loaded: 1, total: 2 });
    fetch(this.url, { method: this.method, headers: this.headers, body, signal: this.controller.signal }).then(
      async (response) => {
        this.status = response.status;
        this.responseText = await response.text();
        emit('load');
      },
      (error: unknown) => {
        emit(error instanceof DOMException && error.name === 'AbortError' ? 'abort' : 'error');
      },
    );
  }
}
