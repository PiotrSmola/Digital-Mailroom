import type { ComponentPropsWithRef } from 'react';
import { Link } from 'react-router';

import { linkClasses } from './styles';

interface TextLinkProps extends ComponentPropsWithRef<typeof Link> {
  /** A link on its own line: 44 px touch target. */
  standalone?: boolean;
}

/** An in-app link (client-side navigation) in the panel's one link style. */
export function TextLink({ standalone = false, className, ...props }: TextLinkProps) {
  return <Link className={linkClasses({ standalone, className })} {...props} />;
}
