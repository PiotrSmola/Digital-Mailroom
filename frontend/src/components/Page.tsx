import type { ReactNode } from 'react';

import { useDocumentTitle } from '../lib/useDocumentTitle';
import { PageHeading } from './PageHeading';

interface PageProps {
  /** id of the <h1>; the page section is labelled by it. */
  headingId: string;
  title: string;
  /** The document title; defaults to `title`. */
  documentTitle?: string;
  /** One sentence under the title: what this view is for. */
  description?: ReactNode;
  /** Buttons or links for the whole view (e.g. "Upload"), right of the title on wide screens. */
  actions?: ReactNode;
  /** Something above the title (e.g. a link back to the list). */
  before?: ReactNode;
  children?: ReactNode;
}

/**
 * The frame of every view: one labelled section, the page heading with its description
 * and actions, then the content. It sets the document title and keeps one spacing rhythm
 * for all views: 24 px between the header and the content and between top-level blocks.
 */
export function Page({ headingId, title, documentTitle, description, actions, before, children }: PageProps) {
  useDocumentTitle(documentTitle ?? title);
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-6">
      {/* A div, not <header>: some tools would count a second banner landmark. */}
      <div className="flex flex-col gap-3">
        {before}
        <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
          {/* Grows into the free width (basis 20rem: below that the actions wrap under it), so
              a long title only breaks when the line is really full. */}
          <div className="flex min-w-0 flex-[1_1_20rem] flex-col gap-1.5">
            <PageHeading id={headingId}>{title}</PageHeading>
            {description ? <p className="max-w-prose text-fg-muted">{description}</p> : null}
          </div>
          {actions ? <div className="flex flex-wrap items-center gap-3">{actions}</div> : null}
        </div>
      </div>
      {children}
    </section>
  );
}
