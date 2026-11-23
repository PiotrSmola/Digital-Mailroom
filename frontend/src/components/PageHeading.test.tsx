import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { PageHeading } from './PageHeading';

describe('PageHeading', () => {
  it('renders an h1 with the given id and text', () => {
    render(<PageHeading id="x-heading">Title</PageHeading>);

    const heading = screen.getByRole('heading', { level: 1, name: 'Title' });
    expect(heading).toHaveAttribute('id', 'x-heading');
  });

  it('is focusable from code but not part of the tab order', async () => {
    const user = userEvent.setup();
    render(
      <>
        <PageHeading id="x-heading">Title</PageHeading>
        <button type="button">After</button>
      </>,
    );
    const heading = screen.getByRole('heading', { level: 1 });

    expect(heading).toHaveAttribute('tabindex', '-1');
    heading.focus();
    expect(document.activeElement).toBe(heading);

    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'After' }));
    await user.tab({ shift: true });
    expect(document.activeElement).not.toBe(heading);
  });

  it('is not a live region and has no role override', () => {
    render(<PageHeading id="x-heading">Title</PageHeading>);

    const heading = screen.getByRole('heading', { level: 1 });
    expect(heading).not.toHaveAttribute('role');
    expect(heading).not.toHaveAttribute('aria-live');
  });
});
