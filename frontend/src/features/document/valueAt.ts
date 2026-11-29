import { pathSegments } from './fieldStates';

/** The value at a contract path (`lines[0].netValue`) or segment list; undefined when absent. */
export function valueAt(source: unknown, path: string | readonly (string | number)[]): unknown {
  const segments = typeof path === 'string' ? pathSegments(path) : path;
  let current: unknown = source;
  for (const segment of segments) {
    if (current === null || typeof current !== 'object') return undefined;
    current = (current as Record<string | number, unknown>)[segment];
  }
  return current;
}
