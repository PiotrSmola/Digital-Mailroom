// QA: the production bundle must not contain MSW or the fixtures. The real check is the
// build in docker/check.sh (it greps the output); these tests guard the ways the bundle
// could start containing them, without running a build: what app code may import, what
// the disabled bootstrap pulls in, and what the gate searches for.
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const root = resolve(import.meta.dirname, '../..');
const src = join(root, 'src');

function walk(directory: string): string[] {
  return readdirSync(directory).flatMap((name) => {
    const path = join(directory, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

const isTest = (path: string) => /\.test\.tsx?$/.test(path);
/** Source that can end up in the browser bundle: everything but tests, test support and the mock itself. */
const bundled = walk(src).filter((path) => /\.tsx?$/.test(path) && !isTest(path) && !path.startsWith(join(src, 'test')) && !path.startsWith(join(src, 'mocks')) && !path.startsWith(join(src, 'qa')));
const importsOf = (path: string) => [...readFileSync(path, 'utf8').matchAll(/(?:from|import)\s*\(?\s*['"]([^'"]+)['"]/g)].map((match) => match[1] ?? '');
const rel = (path: string) => relative(root, path).replaceAll('\\', '/');

describe('what app code may import', () => {
  it('there is app code to check', () => {
    expect(bundled.length).toBeGreaterThan(50);
  });

  it('nothing in the bundle imports msw, the contract fixtures or the mock modules, except the bootstrap alias', () => {
    const offenders: string[] = [];
    for (const path of bundled) {
      for (const specifier of importsOf(path)) {
        const reachesMock = /(^|\/)mocks(\/|$)/.test(specifier) && specifier !== '@mocks/start';
        const reachesMsw = specifier === 'msw' || specifier.startsWith('msw/');
        const reachesFixtures = specifier.includes('@contract/fixtures') || specifier.includes('docs/api/fixtures');
        if (reachesMock || reachesMsw || reachesFixtures) offenders.push(`${rel(path)} imports ${specifier}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  it('only the three known modules use the bootstrap alias (adding a user needs a decision)', () => {
    const users = bundled.filter((path) => importsOf(path).includes('@mocks/start')).map(rel).sort();
    expect(users).toEqual(['src/components/AppShell.tsx', 'src/features/login/LoginPage.tsx', 'src/main.tsx']);
  });

  it('the contract is imported only by tests and the mocks (types come from api/generated, not from docs/api)', () => {
    const offenders = bundled.flatMap((path) => importsOf(path).filter((specifier) => specifier.startsWith('@contract/')).map((specifier) => `${rel(path)} imports ${specifier}`));
    expect(offenders).toEqual([]);
  });
});

describe('the disabled bootstrap (what a production build resolves @mocks/start to)', () => {
  const disabled = readFileSync(join(src, 'mocks/start.disabled.ts'), 'utf8');

  it('has no imports at all, so MSW and the fixtures are never reached through it', () => {
    expect(importsOf(join(src, 'mocks/start.disabled.ts'))).toEqual([]);
    expect(disabled).not.toMatch(/\bimport\b/);
    expect(disabled).not.toMatch(/msw|fixtures|wektra/i);
  });
});

describe('vite.config.ts', () => {
  const config = readFileSync(join(root, 'vite.config.ts'), 'utf8');

  it('selects the bootstrap by a build-time alias, and refuses to build with the mocks switched on', () => {
    expect(config).toMatch(/mocksEnabled\s*\?\s*'src\/mocks\/start\.ts'\s*:\s*'src\/mocks\/start\.disabled\.ts'/);
    expect(config).toMatch(/apply:\s*'build'/);
    expect(config).toMatch(/throw new Error\('VITE_API_MOCKS=1/);
  });

  it('the msw dev plugin only serves, never builds', () => {
    expect(config).toMatch(/apply:\s*'serve'/);
    expect(config).toMatch(/mocksEnabled\s*\?\s*\[/);
  });
});

describe('public/ (copied into every build as it is)', () => {
  it('has no service worker script or fixture files', () => {
    const files = walk(join(root, 'public')).map((path) => relative(join(root, 'public'), path).replaceAll('\\', '/'));
    expect(files.filter((file) => /mockServiceWorker|\.json$|fixtures/i.test(file))).toEqual([]);
    expect(existsSync(join(root, 'public/mockServiceWorker.js'))).toBe(false);
  });

  it('package.json does not register the msw service worker directory (msw init would copy it into public/)', () => {
    const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')) as { msw?: unknown; dependencies?: Record<string, string>; devDependencies?: Record<string, string> };
    expect(pkg.msw).toBeUndefined();
    expect(Object.keys(pkg.dependencies ?? {})).not.toContain('msw');
    expect(Object.keys(pkg.devDependencies ?? {})).toContain('msw');
  });
});

describe('the gate (docker/check.sh)', () => {
  const script = readFileSync(join(root, 'docker/check.sh'), 'utf8');
  const production = script.slice(script.indexOf('production_build()'), script.indexOf('step "API contract'));

  it('builds with the mocks off and fails the step when a marker is found', () => {
    expect(production).toMatch(/VITE_API_MOCKS=\s+npx vite build/);
    expect(production).toMatch(/grep -rlE/);
    expect(production).toMatch(/return 1/);
    expect(script).toMatch(/step "production build without mocks" production_build/);
  });

  it('searches for the service worker, the browser entry of msw, the setup call and fixture data', () => {
    const pattern = /grep -rlE "([^"]+)"/.exec(production)?.[1] ?? '';
    for (const marker of ['mockServiceWorker', 'setupWorker', 'msw/browser', 'wektra.example']) {
      expect(pattern.split('|'), marker).toContain(marker.replace('.', '\\.'));
    }
  });

  it('fixture data cannot get into a bundle unnoticed: the user fixtures carry the marker, and so do most documents', () => {
    const dir = resolve(root, '../docs/api/fixtures');
    if (!existsSync(dir)) return; // the contract is mounted next to the app in the gate; skip elsewhere
    const has = (folder: string, file: string) => readFileSync(join(dir, folder, file), 'utf8').includes('wektra.example');
    const users = readdirSync(join(dir, 'users'));
    const documents = readdirSync(join(dir, 'documents'));
    // Every mock bundle includes the users, so the gate cannot miss it. A few documents carry
    // no e-mail address (nobody of the organisation touched them), which is fine on its own.
    expect(users.filter((file) => !has('users', file))).toEqual([]);
    expect(documents.filter((file) => has('documents', file)).length).toBeGreaterThan(documents.length / 2);
  });

  it('the gate also guards the markers against being removed: the build output is searched recursively and deleted afterwards', () => {
    expect(production).toMatch(/rm -rf "\$out"/);
    expect(production).toMatch(/mktemp -d/);
  });
});
