// Guards for build tooling: TypeScript project split, Vite dev server settings and the
// focus-ring tokens. These run in Node (vitest), so they may read files from the project.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import ts from 'typescript';
import { afterEach, describe, expect, it, vi } from 'vitest';

const root = resolve(import.meta.dirname, '..');

// ----------------------------------------------------------------------------- tsconfig

function diagnosticsFor(configFile: string, virtualFile: string, source: string): string[] {
  const configPath = resolve(root, configFile);
  const read = ts.readConfigFile(configPath, (path) => ts.sys.readFile(path));
  const parsed = ts.parseJsonConfigFileContent(read.config, ts.sys, root);
  const virtualPath = resolve(root, virtualFile);

  const host = ts.createCompilerHost(parsed.options);
  const originalGetSourceFile = host.getSourceFile.bind(host);
  const originalFileExists = host.fileExists.bind(host);
  const originalReadFile = host.readFile.bind(host);
  host.fileExists = (name) => resolve(name) === virtualPath || originalFileExists(name);
  host.readFile = (name) => (resolve(name) === virtualPath ? source : originalReadFile(name));
  host.getSourceFile = (name, languageVersion, ...rest) =>
    resolve(name) === virtualPath
      ? ts.createSourceFile(name, source, languageVersion, true)
      : originalGetSourceFile(name, languageVersion, ...rest);

  const program = ts.createProgram([virtualPath], parsed.options, host);
  return ts
    .getPreEmitDiagnostics(program, program.getSourceFile(virtualPath))
    .map((diagnostic) => ts.flattenDiagnosticMessageText(diagnostic.messageText, '\n'));
}

describe('TypeScript projects', () => {
  const nodeGlobals = 'export const home = process.env.HOME;\n';

  it('the app project rejects Node globals such as `process`', () => {
    const messages = diagnosticsFor('tsconfig.app.json', 'src/__virtual_app.ts', nodeGlobals);

    expect(messages.join('\n')).toContain("Cannot find name 'process'");
  });

  it('the app project has no Node types and excludes test files', () => {
    const read = ts.readConfigFile(resolve(root, 'tsconfig.app.json'), (path) =>
      ts.sys.readFile(path),
    );
    const parsed = ts.parseJsonConfigFileContent(read.config, ts.sys, root);

    expect(parsed.options.types).toEqual(['vite/client']);
    const files = parsed.fileNames.map((name) => name.replaceAll('\\', '/'));
    expect(files.some((name) => /\.test\.tsx?$/.test(name))).toBe(false);
    expect(files.some((name) => name.endsWith('/src/test/setup.ts'))).toBe(false);
    expect(files.some((name) => name.endsWith('/src/main.tsx'))).toBe(true);
  });

  it('the test and node projects do allow Node globals', () => {
    expect(diagnosticsFor('tsconfig.test.json', 'src/__virtual_test.ts', nodeGlobals)).toEqual([]);
    expect(diagnosticsFor('tsconfig.node.json', 'vite.virtual.ts', nodeGlobals)).toEqual([]);
  });

  it('the node project has no DOM types', () => {
    const messages = diagnosticsFor(
      'tsconfig.node.json',
      'vite.virtual.ts',
      'export const title = document.title;\n',
    );

    expect(messages.join('\n')).toContain("Cannot find name 'document'");
  });

  it('the solution file references all three projects', () => {
    const read = ts.readConfigFile(resolve(root, 'tsconfig.json'), (path) =>
      ts.sys.readFile(path),
    );
    const config = read.config as { files: string[]; references: { path: string }[] };

    expect(config.files).toEqual([]);
    expect(config.references.map((reference) => reference.path).sort()).toEqual([
      './tsconfig.app.json',
      './tsconfig.node.json',
      './tsconfig.test.json',
    ]);
  });
});

// ------------------------------------------------------------------------- vite config

describe('Vite dev server configuration', () => {
  afterEach(() => {
    vi.resetModules();
  });

  async function loadConfig(env: Record<string, string>) {
    for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value);
    vi.resetModules();
    const module = (await import('../vite.config')) as { default: Record<string, unknown> };
    return module.default as {
      cacheDir: string;
      server: {
        allowedHosts: string[];
        hmr?: unknown;
        fs: { allow: string[] };
        proxy: Record<string, { target: string; ws?: boolean; configure?: (proxy: unknown) => void }>;
      };
    };
  }

  it('allows the Compose service name `web` as Host header', async () => {
    const config = await loadConfig({});

    expect(config.server.allowedHosts).toEqual(['web']);
  });

  it('does not pin an HMR client port', async () => {
    const config = await loadConfig({ VITE_HMR_CLIENT_PORT: '9999' });

    expect(config.server.hmr).toBeUndefined();
  });

  it('allows serving files from the dependency directory outside the root', async () => {
    const config = await loadConfig({ VITE_DEPS_DIR: '/workspace/node_modules' });

    expect(config.server.fs.allow).toContain('/workspace/node_modules');
    expect(config.server.fs.allow.length).toBeGreaterThanOrEqual(2);
    expect(config.cacheDir).toBe('/workspace/node_modules/.vite');
  });

  it('adds nothing extra to fs.allow outside Docker', async () => {
    const config = await loadConfig({ VITE_DEPS_DIR: '' });

    expect(config.server.fs.allow).toHaveLength(1);
    expect(config.cacheDir).toBe('node_modules/.vite');
  });

  it('proxies the same paths as nginx, anchored, with the websocket path marked ws', async () => {
    const config = await loadConfig({});
    const keys = Object.keys(config.server.proxy);

    expect(keys).toContain('^/ws(?:[/?]|$)');
    expect(config.server.proxy['^/ws(?:[/?]|$)']?.ws).toBe(true);
    const graphql = new RegExp(keys.find((key) => key.includes('graphql')) ?? '$^');
    expect(graphql.test('/graphql')).toBe(true);
    expect(graphql.test('/graphql/x')).toBe(true);
    expect(graphql.test('/graphqlx')).toBe(false);
    const ws = new RegExp('^/ws(?:[/?]|$)');
    expect(ws.test('/wsx')).toBe(false);
  });

  it('overwrites a client-supplied X-Forwarded-For with the socket address', async () => {
    const config = await loadConfig({});
    const proxyOptions = Object.values(config.server.proxy);
    expect(proxyOptions.length).toBeGreaterThan(0);

    for (const options of proxyOptions) {
      let onProxyReq: ((proxyReq: unknown, req: unknown) => void) | undefined;
      options.configure?.({
        on: (event: string, handler: (proxyReq: unknown, req: unknown) => void) => {
          if (event === 'proxyReq') onProxyReq = handler;
        },
      });
      const headers: Record<string, string> = {};
      const proxyReq = { setHeader: (name: string, value: string) => (headers[name] = value) };

      onProxyReq?.(proxyReq, {
        headers: { 'x-forwarded-for': '6.6.6.6' },
        socket: { remoteAddress: '172.18.0.9' },
      });

      expect(headers['x-forwarded-for']).toBe('172.18.0.9');
    }
  });
});

// -------------------------------------------------------------------------- focus ring

function luminance(hex: string): number {
  const channels = [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16) / 255);
  const [r, g, b] = channels.map((value) =>
    value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4,
  ) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [first, second] = [luminance(a), luminance(b)];
  return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
}

describe('focus ring tokens', () => {
  const css = readFileSync(resolve(root, 'src/styles/tokens.css'), 'utf8');

  function token(name: string): { light: string; dark: string } {
    const match = new RegExp(`--dm-color-${name}:\\s*light-dark\\((#[0-9a-f]{6}),\\s*(#[0-9a-f]{6})\\)`, 'i').exec(css);
    if (!match) throw new Error(`token ${name} not found`);
    const [, light = '', dark = ''] = match;
    return { light, dark };
  }

  it('is black in the light theme and white in the dark theme', () => {
    expect(token('focus')).toEqual({ light: '#000000', dark: '#ffffff' });
  });

  it('is no longer the accent colour', () => {
    expect(token('focus')).not.toEqual(token('accent'));
  });

  it.each(['canvas', 'surface', 'surface-muted'])(
    'reaches 3:1 against %s in both themes',
    (background) => {
      const focus = token('focus');
      const bg = token(background);

      expect(contrast(focus.light, bg.light)).toBeGreaterThanOrEqual(3);
      expect(contrast(focus.dark, bg.dark)).toBeGreaterThanOrEqual(3);
    },
  );

  it('reaches 3:1 against the accent fill in the light theme', () => {
    expect(contrast(token('focus').light, token('accent').light)).toBeGreaterThanOrEqual(3);
  });
});
