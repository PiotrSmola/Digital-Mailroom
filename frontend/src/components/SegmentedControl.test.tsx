import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { SegmentedControl } from './SegmentedControl';

function renderControl(value: 'a' | 'b') {
  return render(
    <SegmentedControl
      legend="Choice"
      value={value}
      onChange={() => undefined}
      options={[
        { value: 'a', label: 'Alpha' },
        { value: 'b', label: 'Beta' },
      ]}
    />,
  );
}

function segment(name: string): HTMLElement {
  const label = screen.getByRole('radio', { name }).closest('label');
  if (!label) throw new Error(`no label around ${name}`);
  return label;
}

const FORCED_RING = 'forced-colors:has-focus-visible:outline-[CanvasText]';

// jsdom applies no Tailwind CSS, so these check the classes. How the ring looks in light,
// dark and forced-colours modes is verified in a real browser.
describe('SegmentedControl focus ring', () => {
  it('draws the ring with the focus token, offset by 2px, on every segment', () => {
    renderControl('a');

    for (const name of ['Alpha', 'Beta']) {
      expect(segment(name)).toHaveClass(
        'has-focus-visible:outline-2',
        'has-focus-visible:outline-offset-2',
        'has-focus-visible:outline-focus',
      );
    }
  });

  it('switches the checked segment ring to CanvasText in forced-colours mode', () => {
    renderControl('a');

    expect(segment('Alpha')).toHaveClass(FORCED_RING);
    expect(segment('Alpha')).toHaveClass('forced-colors:forced-color-adjust-none');
    expect(segment('Alpha')).toHaveClass('forced-colors:bg-[Highlight]');
  });

  it('leaves the system colours alone on the unchecked segments', () => {
    renderControl('a');

    expect(segment('Beta')).not.toHaveClass('forced-colors:forced-color-adjust-none');
    expect(segment('Beta')).not.toHaveClass(FORCED_RING);
  });

  it('moves the forced-colours treatment with the selection', () => {
    renderControl('b');

    expect(segment('Beta')).toHaveClass(FORCED_RING);
    expect(segment('Alpha')).not.toHaveClass(FORCED_RING);
  });

  it('transitions only colours, so the outline does not fade in', () => {
    renderControl('a');

    const classes = segment('Alpha').className.split(/\s+/);
    expect(classes).toContain('transition-[background-color,color]');
    expect(classes).not.toContain('transition-colors');
    expect(classes).not.toContain('transition');
  });
});
