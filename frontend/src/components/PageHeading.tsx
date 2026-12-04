import { useEffect, useRef, type ReactNode } from 'react';

interface PageHeadingProps {
  id: string;
  children: ReactNode;
}

/**
 * The single <h1> of a view. It is programmatically focusable (tabIndex -1, not in the
 * tab order): after client-side navigation the app shell moves focus here, so screen
 * readers announce the new page. The focus ring only shows for keyboard users
 * (:focus-visible), not after a mouse click. Long words (file names, invoice numbers)
 * wrap instead of overflowing on narrow screens.
 *
 * A view whose code loads lazily has no heading yet when the shell moves focus, which
 * then lands on <main>; the heading takes it over when it appears, as long as nothing
 * else got it in between.
 */
export function PageHeading({ id, children }: PageHeadingProps) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const active = document.activeElement;
    if (active instanceof HTMLElement && active.tagName === 'MAIN' && active.contains(ref.current)) {
      ref.current?.focus({ preventScroll: true });
    }
  }, []);
  return (
    <h1
      ref={ref}
      id={id}
      tabIndex={-1}
      // px-1.5 with -mx-1.5 gives the focus ring room beside the text while the text stays
      // aligned with the content below; offset 0 keeps the ring close above and below,
      // clear of the next line.
      className="-mx-1.5 w-fit max-w-full rounded-md px-1.5 text-2xl font-semibold tracking-tight break-words text-fg focus-visible:outline-offset-0"
    >
      {children}
    </h1>
  );
}
