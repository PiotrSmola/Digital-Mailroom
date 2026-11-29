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
  }, 15_000);

  it('the node project has no DOM types', () => {
    const messages = diagnosticsFor(
      'tsconfig.node.json',
      'vite.virtual.ts',
      'export const title = document.title;\n',
    );

    expect(messages.join('\n')).toContain("Cannot find name 'document'");
  });

  it('the test project lists only tests, the test setup and type declarations', () => {
    const read = ts.readConfigFile(resolve(root, 'tsconfig.test.json'), (path) =>
      ts.sys.readFile(path),
    );
    const parsed = ts.parseJsonConfigFileContent(read.config, ts.sys, root);
    const files = parsed.fileNames.map((name) =>
      name.replaceAll('\\', '/').replace(/^.*\/src\//, 'src/'),
    );

    expect(files.length).toBeGreaterThan(5);
    for (const file of files) {
      expect(file).toMatch(/\.test\.tsx?$|^src\/test\/|\.d\.ts$/);
    }
    expect(files).toContain('src/test/setup.ts');
    expect(files).toContain('src/tooling.test.ts');
    expect(files).toContain('src/i18next.d.ts');
    for (const appFile of ['src/main.tsx', 'src/routes.tsx', 'src/components/AppShell.tsx']) {
      expect(files).not.toContain(appFile);
    }
  });

  it('the solution file references all four projects', () => {
    const read = ts.readConfigFile(resolve(root, 'tsconfig.json'), (path) =>
      ts.sys.readFile(path),
    );
    const config = read.config as { files: string[]; references: { path: string }[] };

    expect(config.files).toEqual([]);
    expect(config.references.map((reference) => reference.path).sort()).toEqual([
      './tsconfig.app.json',
      './tsconfig.e2e.json',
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
      test: { fsModuleCachePath?: string };
      server: {
        allowedHosts: string[];
        hmr?: unknown;
        fs: { allow: string[] };
        proxy: Record<string, { target: string; ws?: boolean; configure?: (proxy: unknown) => void }>;
      };
    };
  }

  it('allows the Compose service names `web` and `web-mock` as Host header', async () => {
    const config = await loadConfig({});

    expect(config.server.allowedHosts).toEqual(['web', 'web-mock']);
  });

  it('does not pin an HMR client port', async () => {
    const config = await loadConfig({ VITE_HMR_CLIENT_PORT: '9999' });

    expect(config.server.hmr).toBeUndefined();
  });

  it('allows serving files from the dependency directory outside the root', async () => {
    const config = await loadConfig({ VITE_DEPS_DIR: '/workspace/node_modules' });

    expect(config.server.fs.allow).toContain('/workspace/node_modules');
    expect(config.server.fs.allow.length).toBeGreaterThanOrEqual(3);
    expect(config.cacheDir).toBe('/workspace/node_modules/.vite');
  });

  it('keeps the Vitest module cache next to the dependencies in Docker', async () => {
    const config = await loadConfig({ VITE_DEPS_DIR: '/workspace/node_modules' });

    expect(config.test.fsModuleCachePath).toBe('/workspace/node_modules/.vitest-cache');
  });

  it('leaves the Vitest cache at its default outside Docker', async () => {
    const config = await loadConfig({ VITE_DEPS_DIR: '' });

    expect(config.test.fsModuleCachePath).toBeUndefined();
  });

  it('adds only the API contract to fs.allow outside Docker', async () => {
    const config = await loadConfig({ VITE_DEPS_DIR: '' });

    expect(config.server.fs.allow).toHaveLength(2);
    expect(config.server.fs.allow[1]?.replaceAll('\\', '/')).toMatch(/\/docs\/api$/);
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

describe('focus ring tokens', () => {
  const css = readFileSync(resolve(root, 'src/styles/tokens.css'), 'utf8');

  function token(name: string): { light: string; dark: string } {
    const match = new RegExp(`--dm-color-${name}:\\s*light-dark\\((#[0-9a-f]{6}),\\s*(#[0-9a-f]{6})\\)`, 'i').exec(css);
    if (!match) throw new Error(`token ${name} not found`);
    const [, light = '', dark = ''] = match;
    return { light: light.toLowerCase(), dark: dark.toLowerCase() };
  }

  it('defines a focus colour for each theme', () => {
    const focus = token('focus');

    expect(focus.light).toMatch(/^#[0-9a-f]{6}$/);
    expect(focus.dark).toMatch(/^#[0-9a-f]{6}$/);
    expect(focus.light).not.toBe(focus.dark);
  });

  it('is what the global :focus-visible rule draws, with a 2px offset', () => {
    const rule = /:focus-visible\s*\{([^}]*)\}/.exec(
      readFileSync(resolve(root, 'src/styles/index.css'), 'utf8'),
    );

    expect(rule?.[1]).toContain('outline: 2px solid var(--dm-color-focus)');
    expect(rule?.[1]).toContain('outline-offset: 2px');
  });

  it.each(['canvas', 'surface', 'surface-muted'])(
    'differs from the %s background in both themes',
    (name) => {
      const focus = token('focus');
      const background = token(name);

      expect(focus.light).not.toBe(background.light);
      expect(focus.dark).not.toBe(background.dark);
    },
  );

  it('differs from the accent fill it surrounds, in both themes', () => {
    const focus = token('focus');
    const accent = token('accent');

    expect(focus.light).not.toBe(accent.light);
    expect(focus.dark).not.toBe(accent.dark);
  });
});

// ------------------------------------------------------------------------- Playwright

describe('Playwright versions', () => {
  it('the e2e image tag matches the exact @playwright/test version (browsers and library agree)', () => {
    const pkg = JSON.parse(readFileSync(resolve(root, 'package.json'), 'utf8')) as {
      devDependencies: Record<string, string>;
    };
    const dockerfile = readFileSync(resolve(root, 'Dockerfile'), 'utf8');
    const version = pkg.devDependencies['@playwright/test'];

    expect(version).toMatch(/^\d+\.\d+\.\d+$/);
    expect(dockerfile).toContain(`ARG PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright:v${String(version)}-noble`);
  });
});
