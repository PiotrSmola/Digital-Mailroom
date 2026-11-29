// The UI kit for assistive technology and the keyboard: roles, names, states, focus.
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Check } from 'lucide-react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { DOCUMENT_STATUSES, FIELD_STATES } from '../../api/enums';
import { ApiError } from '../../api/errors';
import { renderWithProviders } from '../../test/render';
import { FieldStateBadge, StatusBadge } from './Badge';
import { Button } from './Button';
import { Dialog, DialogActions, DialogClose, DialogContent, DialogTrigger } from './Dialog';
import { Checkbox, SelectField, TextField } from './Field';
import { Menu, MenuContent, MenuItem, MenuTrigger } from './Menu';
import { Notice } from './Notice';
import { Pagination } from './Pagination';
import { EmptyState, ErrorState, LoadingState } from './States';
import { SortableHeaderCell, Table, TableBody, TableCell, TableHead, TableRow, TableScroller } from './Table';
import { Tab, TabList, TabPanel, Tabs } from './Tabs';
import { toast } from './toast-store';

describe('Button', () => {
  it('is a button named by its label, with a decorative icon', () => {
    render(<Button icon={Check}>Zatwierdź</Button>);
    const button = screen.getByRole('button', { name: 'Zatwierdź' });
    expect(button).toHaveAttribute('type', 'button');
    expect(button.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('while loading: busy, aria-disabled, ignores clicks but keeps the focus', async () => {
    const user = userEvent.setup();
    const onClick = vi.fn();
    render(
      <Button loading onClick={onClick}>
        Zapisz
      </Button>,
    );
    const button = screen.getByRole('button', { name: 'Zapisz' });
    await user.click(button);

    expect(onClick).not.toHaveBeenCalled();
    expect(button).toHaveAttribute('aria-busy', 'true');
    expect(button).toHaveAttribute('aria-disabled', 'true');
    expect(button).not.toBeDisabled();
    expect(document.activeElement).toBe(button);
  });
});

describe('form fields', () => {
  it('ties label, hint and error to the control', () => {
    render(<TextField label="NIP" hint="10 cyfr" error="Niepoprawny format." defaultValue="1" required />);
    const input = screen.getByRole('textbox', { name: 'NIP' });

    expect(input).toHaveAccessibleDescription('10 cyfr Niepoprawny format.');
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(input).toHaveAttribute('aria-required', 'true');
  });

  it('has no error state without an error', () => {
    render(<TextField label="Numer" />);
    const input = screen.getByRole('textbox', { name: 'Numer' });

    expect(input).not.toHaveAttribute('aria-invalid');
    expect(input).not.toHaveAttribute('aria-describedby');
  });

  it('select and checkbox are native and labelled', async () => {
    const user = userEvent.setup();
    render(
      <>
        <SelectField label="Powód" defaultValue="a">
          <option value="a">A</option>
          <option value="b">B</option>
        </SelectField>
        <Checkbox label="Zapłacona" hint="Nic do zapłaty" />
      </>,
    );
    await user.selectOptions(screen.getByRole('combobox', { name: 'Powód' }), 'b');
    await user.click(screen.getByText('Zapłacona'));

    expect(screen.getByRole('combobox', { name: 'Powód' })).toHaveValue('b');
    expect(screen.getByRole('checkbox', { name: 'Zapłacona' })).toBeChecked();
    expect(screen.getByRole('checkbox')).toHaveAccessibleDescription('Nic do zapłaty');
  });
});

describe('badges', () => {
  it('every status shows an icon and its name (never colour alone)', () => {
    render(
      <>
        {DOCUMENT_STATUSES.map((status) => (
          <StatusBadge key={status} status={status} />
        ))}
      </>,
    );
    for (const name of ['Przyjęty', 'Do sprawdzenia', 'Zatwierdzony', 'Odrzucony', 'Błąd przetwarzania']) {
      const badge = screen.getByText(name).parentElement;
      expect(badge?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    }
    const icons = new Set(
      DOCUMENT_STATUSES.map((status) => screen.getByText(new RegExp(`^${statusName(status)}$`)).parentElement?.querySelector('svg')?.getAttribute('class')),
    );
    expect(icons.size).toBe(DOCUMENT_STATUSES.length);
  });

  it('field states: full label, or icon with a screen-reader label and a tooltip', () => {
    render(
      <>
        {FIELD_STATES.map((state) => (
          <FieldStateBadge key={state} state={state} compact />
        ))}
      </>,
    );
    expect(screen.getByText('Niepotwierdzone')).toHaveClass('sr-only');
    expect(screen.getByText('Niepotwierdzone').parentElement).toHaveAttribute('title', expect.stringContaining('Sprawdź ją'));
  });
});

function statusName(status: (typeof DOCUMENT_STATUSES)[number]): string {
  return {
    RECEIVED: 'Przyjęty',
    TEXT_READY: 'Tekst odczytany',
    CLASSIFIED: 'Typ rozpoznany',
    EXTRACTED: 'Dane odczytane',
    NEEDS_REVIEW: 'Do sprawdzenia',
    APPROVED: 'Zatwierdzony',
    REJECTED: 'Odrzucony',
    EXPORTED: 'Wyeksportowany',
    FAILED: 'Błąd przetwarzania',
  }[status];
}

describe('Dialog', () => {
  it('moves focus in, closes with Escape and returns focus to the trigger', async () => {
    const user = userEvent.setup();
    render(
      <Dialog>
        <DialogTrigger>Odrzuć</DialogTrigger>
        <DialogContent title="Odrzucić dokument?" description="Tego nie można cofnąć.">
          <DialogActions>
            <DialogClose>Anuluj</DialogClose>
          </DialogActions>
        </DialogContent>
      </Dialog>,
    );
    const trigger = screen.getByRole('button', { name: 'Odrzuć' });
    await user.click(trigger);

    const dialog = screen.getByRole('dialog', { name: 'Odrzucić dokument?' });
    expect(dialog).toHaveAccessibleDescription('Tego nie można cofnąć.');
    expect(dialog).toContainElement(document.activeElement as HTMLElement);

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(document.activeElement).toBe(trigger);
  });

  it('keeps Tab inside the dialog', async () => {
    const user = userEvent.setup();
    render(
      <>
        <button type="button">outside</button>
        <Dialog defaultOpen>
          <DialogContent title="Okno">
            <DialogClose>Anuluj</DialogClose>
          </DialogContent>
        </Dialog>
      </>,
    );
    const dialog = screen.getByRole('dialog', { name: 'Okno' });
    for (let i = 0; i < 4; i++) {
      await user.tab();
      expect(dialog).toContainElement(document.activeElement as HTMLElement);
    }
  });
});

describe('Menu', () => {
  it('opens from the keyboard and runs an item', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(
      <Menu>
        <MenuTrigger>Konto</MenuTrigger>
        <MenuContent>
          <MenuItem onSelect={onSelect}>Wyloguj się</MenuItem>
        </MenuContent>
      </Menu>,
    );
    screen.getByRole('button', { name: 'Konto' }).focus();
    await user.keyboard('{Enter}');
    const item = await screen.findByRole('menuitem', { name: 'Wyloguj się' });
    expect(document.activeElement).toBe(item);
    await user.keyboard('{Enter}');

    expect(onSelect).toHaveBeenCalledOnce();
  });
});

describe('Tabs', () => {
  it('moves between tabs with the arrow keys and shows the matching panel', async () => {
    const user = userEvent.setup();
    render(
      <Tabs defaultValue="document">
        <TabList aria-label="Widok">
          <Tab value="document">Dokument</Tab>
          <Tab value="data">Dane</Tab>
        </TabList>
        <TabPanel value="document">Podgląd</TabPanel>
        <TabPanel value="data">Pola</TabPanel>
      </Tabs>,
    );
    screen.getByRole('tab', { name: 'Dokument' }).focus();
    await user.keyboard('{ArrowRight}');

    expect(screen.getByRole('tab', { name: 'Dane' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel', { name: 'Dane' })).toHaveTextContent('Pola');
  });
});

describe('Table', () => {
  function SortableTable() {
    const [direction, setDirection] = useState<'ascending' | 'descending'>('ascending');
    return (
      <>
        <h2 id="t">Dokumenty</h2>
        <TableScroller labelledBy="t">
          <Table>
            <TableHead>
              <TableRow>
                <SortableHeaderCell
                  label="Data"
                  direction={direction}
                  onSort={() => {
                    setDirection(direction === 'ascending' ? 'descending' : 'ascending');
                  }}
                />
              </TableRow>
            </TableHead>
            <TableBody>
              <TableRow>
                <TableCell>1 lis 2026</TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </TableScroller>
      </>
    );
  }

  it('is a real table in a focusable, named scroll region with aria-sort on the sorted column', async () => {
    const user = userEvent.setup();
    render(<SortableTable />);

    expect(screen.getByRole('region', { name: 'Dokumenty' })).toHaveAttribute('tabindex', '0');
    const header = screen.getByRole('columnheader', { name: 'Data' });
    expect(header).toHaveAttribute('aria-sort', 'ascending');
    await user.click(within(header).getByRole('button', { name: 'Data' }));
    expect(header).toHaveAttribute('aria-sort', 'descending');
    expect(screen.getByRole('cell', { name: '1 lis 2026' })).toBeInTheDocument();
  });
});

describe('Pagination', () => {
  it('is a named navigation; unavailable buttons stay focusable and do nothing', async () => {
    const user = userEvent.setup();
    const onNext = vi.fn();
    const onPrevious = vi.fn();
    render(<Pagination page={1} pageSize={25} pageCount={14} total={14} hasNext={false} onNext={onNext} onPrevious={onPrevious} />);
    const nav = screen.getByRole('navigation', { name: 'Strony wyników' });
    const next = within(nav).getByRole('button', { name: 'Następna strona' });

    await user.click(next);
    await user.click(within(nav).getByRole('button', { name: 'Poprzednia strona' }));

    expect(onNext).not.toHaveBeenCalled();
    expect(onPrevious).not.toHaveBeenCalled();
    expect(next).toHaveAttribute('aria-disabled', 'true');
    expect(within(nav).getByText('1–14 z 14')).toBeInTheDocument();
  });
});

describe('states', () => {
  it('loading is a polite status with a label', () => {
    render(<LoadingState label="Wczytywanie dokumentów" />);
    expect(screen.getByRole('status')).toHaveTextContent('Wczytywanie dokumentów');
  });

  it('empty state has a heading at the level asked for', () => {
    render(<EmptyState title="Brak dokumentów" headingLevel={3} />);
    expect(screen.getByRole('heading', { level: 3, name: 'Brak dokumentów' })).toBeInTheDocument();
  });

  it('error state explains the code and offers to retry', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    render(<ErrorState error={new ApiError({ status: 0, code: 'network_error' })} onRetry={onRetry} />);

    expect(screen.getByRole('heading', { name: 'Nie udało się wczytać danych' })).toBeInTheDocument();
    expect(screen.getByText('Brak połączenia z serwerem. Sprawdź sieć i spróbuj ponownie.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it('notice can be dismissed with a named button', async () => {
    const user = userEvent.setup();
    const onDismiss = vi.fn();
    render(
      <Notice tone="danger" role="alert" onDismiss={onDismiss}>
        Błąd
      </Notice>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Błąd');
    await user.click(screen.getByRole('button', { name: 'Ukryj' }));
    expect(onDismiss).toHaveBeenCalledOnce();
  });
});

describe('Toaster', () => {
  it('shows a notification with its title and a named close button', async () => {
    renderWithProviders(<p>page</p>);
    act(() => {
      toast({ tone: 'success', title: 'Dokument zatwierdzono', description: 'invoice-pdf-0002.pdf' });
    });

    const region = screen.getByRole('region', { name: /^Powiadomienia/ });
    expect(await within(region).findByText('Dokument zatwierdzono')).toBeInTheDocument();
    expect(within(region).getByRole('button', { name: 'Zamknij powiadomienie' })).toBeInTheDocument();
  });
});
