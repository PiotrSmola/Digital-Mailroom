// Live updates of the inbox rows (docs/api/events.md, "What the panel does with events").
// Events only invalidate the list; this hook compares each refetch of the same page with
// the previous one and
// - marks new and changed rows for a few seconds (a highlight, and "New" as text),
// - announces them politely ("1 new document", "invoice.pdf: Approved") without moving
//   focus,
// - keeps the rows still while the pointer is over the list: the order shown is frozen
//   (changed rows still update in place) and new rows join when the pointer leaves, so
//   nothing jumps under the cursor. The user's own uploads are the exception: they asked
//   for them, so they show at once (at the top) even then.
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import type { DocumentStatus } from '../../api/enums';
import { enumLabel } from '../../lib/codes';
import type { InboxDocumentRowFragment } from './inboxDocuments.generated';

export type Row = InboxDocumentRowFragment;
export type RowMark = 'new' | 'changed';

/** How long a new or changed row stays highlighted. */
export const HIGHLIGHT_MS = 8000;

interface Tracked {
  rows: readonly Row[] | undefined;
  key: string | null;
  statuses: ReadonlyMap<string, DocumentStatus>;
  /** The latest `receivedAt` seen for this key: only rows after it count as new. */
  newest: string;
  marks: ReadonlyMap<string, { mark: RowMark; batch: number }>;
  batch: number;
  announcement: string;
}

const INITIAL: Tracked = { rows: undefined, key: null, statuses: new Map(), newest: '', marks: new Map(), batch: 0, announcement: '' };

interface Frozen {
  key: string;
  ids: string[];
  rows: ReadonlyMap<string, Row>;
}

export function useLiveRows(rows: readonly Row[] | undefined, dataKey: string | null, ownUploads: ReadonlySet<string>) {
  const { t } = useTranslation('inbox');
  const [tracked, setTracked] = useState<Tracked>(INITIAL);
  const [frozen, setFrozen] = useState<Frozen | null>(null);

  // Compare with the previous rows during render (state derived from the previous
  // render), so the marks show in the same paint as the new data.
  if (rows && dataKey !== null && (rows !== tracked.rows || dataKey !== tracked.key)) {
    const statuses = new Map(rows.map((row) => [row.id, row.status]));
    const newestNow = rows.reduce((max, row) => (row.receivedAt > max ? row.receivedAt : max), '');
    if (tracked.key !== dataKey) {
      // Another page, filter or order: a fresh start, nothing to announce.
      setTracked({ ...INITIAL, rows, key: dataKey, statuses, newest: newestNow, batch: tracked.batch, announcement: tracked.announcement });
    } else {
      const added = rows.filter((row) => !tracked.statuses.has(row.id) && row.receivedAt > tracked.newest);
      const changed = rows.filter((row) => {
        const before = tracked.statuses.get(row.id);
        return before !== undefined && before !== row.status;
      });
      const next: Tracked = {
        ...tracked,
        rows,
        statuses,
        newest: newestNow > tracked.newest ? newestNow : tracked.newest,
      };
      if (added.length || changed.length) {
        const batch = tracked.batch + 1;
        const marks = new Map(tracked.marks);
        for (const row of changed) marks.set(row.id, { mark: marks.get(row.id)?.mark === 'new' ? 'new' : 'changed', batch });
        for (const row of added) marks.set(row.id, { mark: 'new', batch });
        const parts: string[] = [];
        if (added.length) parts.push(t('live.new', { count: added.length }));
        const [only] = changed;
        if (changed.length === 1 && only) {
          parts.push(t('live.statusChanged', { name: only.file.filename, status: enumLabel('DocumentStatus', only.status) }));
        } else if (changed.length > 1) {
          parts.push(t('live.changed', { count: changed.length }));
        }
        // A trailing no-break space on every other batch makes screen readers announce a
        // sentence that happens to repeat the previous one.
        next.announcement = `${parts.join('. ')}.${batch % 2 ? '' : ' '}`;
        next.marks = marks;
        next.batch = batch;
      }
      setTracked(next);
    }
  }

  // Each batch of marks fades after HIGHLIGHT_MS.
  const latestBatch = tracked.batch;
  useEffect(() => {
    if (latestBatch === 0) return;
    const timer = setTimeout(() => {
      setTracked((current) => {
        const marks = new Map([...current.marks].filter(([, entry]) => entry.batch > latestBatch));
        return marks.size === current.marks.size ? current : { ...current, marks };
      });
    }, HIGHLIGHT_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [latestBatch]);

  // While the pointer is over the list, keep the order it saw.
  let shown: readonly Row[] = rows ?? [];
  if (frozen && rows && frozen.key === dataKey) {
    const latest = new Map(rows.map((row) => [row.id, row]));
    const held = new Set(frozen.ids);
    shown = [
      ...rows.filter((row) => ownUploads.has(row.id) && !held.has(row.id)),
      ...frozen.ids.flatMap((id) => {
        const row = latest.get(id) ?? frozen.rows.get(id);
        return row ? [row] : [];
      }),
    ];
  }

  return {
    rows: shown,
    markOf: (id: string): RowMark | undefined => tracked.marks.get(id)?.mark,
    announcement: tracked.announcement,
    /** Spread onto the list container. */
    freezeHandlers: {
      onPointerEnter: () => {
        if (dataKey !== null) setFrozen({ key: dataKey, ids: shown.map((row) => row.id), rows: new Map(shown.map((row) => [row.id, row])) });
      },
      onPointerLeave: () => {
        setFrozen(null);
      },
    },
  };
}
