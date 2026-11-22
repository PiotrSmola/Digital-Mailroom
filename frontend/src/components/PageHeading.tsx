import type { ReactNode } from 'react';

interface PageHeadingProps {
  id: string;
  children: ReactNode;
}

/**
 * The single <h1> of a view. It is programmatically focusable (tabIndex -1, not in the
 * tab order): after client-side navigation the app shell moves focus here, so screen
 * readers announce the new page. The focus ring only shows for keyboard users
 * (:focus-visible), not after a mouse click.
 */
export function PageHeading({ id, children }: PageHeadingProps) {
  return (
    <h1
      id={id}
      tabIndex={-1}
      className="w-fit max-w-full rounded-sm text-2xl font-semibold tracking-tight text-fg"
    >
      {children}
    </h1>
  );
}
