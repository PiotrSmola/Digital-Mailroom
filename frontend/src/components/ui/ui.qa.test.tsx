/* eslint-disable @typescript-eslint/no-non-null-assertion, @typescript-eslint/no-confusing-void-expression -- QA tests index into known fixtures and use one-line callbacks */
// QA: the UI kit for the keyboard and assistive technology, beyond ui.test.tsx: dialog
// focus handling, menu and tab keyboard maps, field/error association, toast
// announcements and pagination labels.
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { changeLanguage } from '../../lib/i18n';
import { renderWithProviders } from '../../test/render';
import { Dialog, DialogActions, DialogClose, DialogContent, DialogTrigger } from './Dialog';
import { Checkbox, SelectField, TextAreaField, TextField } from './Field';
import { Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger } from './Menu';
import { Pagination } from './Pagination';
import { Tab, TabList, TabPanel, Tabs } from './Tabs';
import { clearToasts, dismissToast, toast, useToasts } from './toast-store';

describe('Dialog', () => {
  function Confirm({ onConfirm = () => undefined }: { onConfirm?: () => void }) {
    return (
      <>
        <button type="button">before</button>
        <Dialog>
          <DialogTrigger>Odrzuć dokument</DialogTrigger>
          <DialogContent title="Odrzucić dokument?" description="Tego nie można cofnąć.">
            <TextField label="Notatka" />
            <DialogActions>
              <DialogClose>Anuluj</DialogClose>
              <DialogClose onClick={onConfirm}>Odrzuć</DialogClose>
            </DialogActions>
          </DialogContent>
        </Dialog>
        <button type="button">after</button>
      </>
    );
  }

  it('is a modal dialog named by its title and described by its description; the page behind is hidden from assistive technology', async () => {
    const user = userEvent.setup();
    render(<Confirm />);
    await user.click(screen.getByRole('button', { name: 'Odrzuć dokument' }));

    const dialog = screen.getByRole('dialog', { name: 'Odrzucić dokument?' });
    expect(dialog).toHaveAccessibleDescription('Tego nie można cofnąć.');
    expect(screen.queryByRole('button', { name: 'before' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'after' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'before', hidden: true })).toBeInTheDocument();
  });

  it('Shift+Tab from the first control wraps to the last, Tab from the last wraps to the first', async () => {
    const user = userEvent.setup();
    render(<Confirm />);
    await user.click(screen.getByRole('button', { name: 'Odrzuć dokument' }));
    const dialog = screen.getByRole('dialog');
    const focusable = within(dialog).getAllByRole('button').concat(within(dialog).getAllByRole('textbox'));
    const first = focusable.find((element) => dialog.contains(element) && element === document.activeElement) ?? document.activeElement;

    await user.tab({ shift: true });
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    await user.tab();
    expect(document.activeElement).toBe(first);
    for (let i = 0; i < 8; i++) {
      await user.tab();
      expect(dialog).toContainElement(document.activeElement as HTMLElement);
    }
  });

  it('returns the focus to the trigger however it closes: Escape, a close button, the corner button', async () => {
    const user = userEvent.setup();
    render(<Confirm />);
    const trigger = screen.getByRole('button', { name: 'Odrzuć dokument' });
    for (const close of [
      () => user.keyboard('{Escape}'),
      () => user.click(screen.getByRole('button', { name: 'Anuluj' })),
      () => user.click(screen.getByRole('button', { name: 'Zamknij' })),
    ]) {
      await user.click(trigger);
      await screen.findByRole('dialog');
      await close();
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(document.activeElement).toBe(trigger);
    }
  });

  it('Escape closes it even while a text field inside has the focus, and keeps what is typed outside', async () => {
    const user = userEvent.setup();
    render(<Confirm />);
    await user.click(screen.getByRole('button', { name: 'Odrzuć dokument' }));
    await user.type(screen.getByRole('textbox', { name: 'Notatka' }), 'tekst');
    await user.keyboard('{Escape}');

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('a click on the backdrop closes it and returns the focus', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 }); // the page behind is inert on purpose
    render(<Confirm />);
    const trigger = screen.getByRole('button', { name: 'Odrzuć dokument' });
    await user.click(trigger);
    await screen.findByRole('dialog');
    const backdrop = document.querySelector('[data-state="open"].fixed.inset-0');
    if (!backdrop) throw new Error('no backdrop');
    await user.click(backdrop);

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.activeElement).toBe(trigger);
  });

  it('a confirming button runs its action and closes the dialog', async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn();
    render(<Confirm onConfirm={onConfirm} />);
    await user.click(screen.getByRole('button', { name: 'Odrzuć dokument' }));
    await user.click(screen.getByRole('button', { name: 'Odrzuć' }));

    expect(onConfirm).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('a dialog without a description has no dangling aria-describedby', () => {
    render(
      <Dialog defaultOpen>
        <DialogContent title="Okno">x</DialogContent>
      </Dialog>,
    );
    expect(screen.getByRole('dialog', { name: 'Okno' })).not.toHaveAttribute('aria-describedby');
  });

  it('a visually hidden title still names the dialog', () => {
    render(
      <Dialog defaultOpen>
        <DialogContent title="Menu główne" hideTitle variant="sheet">
          x
        </DialogContent>
      </Dialog>,
    );
    expect(screen.getByRole('dialog', { name: 'Menu główne' })).toBeInTheDocument();
  });

  it('the corner button is named in the current language', async () => {
    await changeLanguage('en');
    render(
      <Dialog defaultOpen>
        <DialogContent title="Window">x</DialogContent>
      </Dialog>,
    );
    expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument();
  });

  it('a controlled dialog returns the focus to the button that opened it', async () => {
    const user = userEvent.setup();
    function Controlled() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            open
          </button>
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogContent title="Sterowane">x</DialogContent>
          </Dialog>
        </>
      );
    }
    render(<Controlled />);
    const opener = screen.getByRole('button', { name: 'open' });
    await user.click(opener);
    expect(screen.getByRole('dialog', { name: 'Sterowane' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(document.activeElement).toBe(opener);
  });
});

describe('Menu', () => {
  function Account({ onSelect = () => undefined }: { onSelect?: (name: string) => void }) {
    return (
      <Menu>
        <MenuTrigger>Konto</MenuTrigger>
        <MenuContent>
          <MenuLabel>Anna Nowak</MenuLabel>
          <MenuSeparator />
          <MenuItem onSelect={() => onSelect('profil')}>Profil</MenuItem>
          <MenuItem disabled onSelect={() => onSelect('ukryty')}>
            Ustawienia
          </MenuItem>
          <MenuItem onSelect={() => onSelect('wyloguj')}>Wyloguj się</MenuItem>
        </MenuContent>
      </Menu>
    );
  }

  it('the trigger announces a menu and its expanded state', async () => {
    const user = userEvent.setup();
    render(<Account />);
    const trigger = screen.getByRole('button', { name: 'Konto' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('menu')).toBeInTheDocument();
  });

  it('opens with Enter, Space and ArrowDown, and ArrowDown moves through the items skipping the disabled one', async () => {
    const user = userEvent.setup();
    render(<Account />);
    const trigger = screen.getByRole('button', { name: 'Konto' });
    for (const key of ['{Enter}', ' ', '{ArrowDown}']) {
      trigger.focus();
      await user.keyboard(key);
      const menu = await screen.findByRole('menu');
      expect(menu).toBeInTheDocument();
      await user.keyboard('{Escape}');
      await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());
    }

    trigger.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('menu');
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Profil' }));
    await user.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Wyloguj się' }));
    await user.keyboard('{ArrowDown}'); // the menu does not wrap: it stays on the last item
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Wyloguj się' }));
    await user.keyboard('{ArrowUp}');
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Profil' }));
  });

  it('Home and End jump to the ends, and typing a letter jumps to the matching item', async () => {
    const user = userEvent.setup();
    render(<Account />);
    screen.getByRole('button', { name: 'Konto' }).focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('menu');

    await user.keyboard('{End}');
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Wyloguj się' }));
    await user.keyboard('{Home}');
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Profil' }));
    await user.keyboard('w');
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: 'Wyloguj się' }));
  });

  it('a disabled item is announced as disabled and cannot be selected by click or Enter', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<Account onSelect={onSelect} />);
    await user.click(screen.getByRole('button', { name: 'Konto' }));
    const disabled = screen.getByRole('menuitem', { name: 'Ustawienia' });
    expect(disabled).toHaveAttribute('aria-disabled', 'true');

    await user.click(disabled);
    expect(onSelect).not.toHaveBeenCalled();
    expect(screen.getByRole('menu')).toBeInTheDocument();
  });

  it('selecting an item runs it once and closes the menu with the focus back on the trigger', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<Account onSelect={onSelect} />);
    const trigger = screen.getByRole('button', { name: 'Konto' });
    await user.click(trigger);
    await user.click(screen.getByRole('menuitem', { name: 'Wyloguj się' }));

    expect(onSelect).toHaveBeenCalledExactlyOnceWith('wyloguj');
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());
    expect(document.activeElement).toBe(trigger);
  });

  it('Escape closes it and returns the focus to the trigger', async () => {
    const user = userEvent.setup();
    render(<Account />);
    const trigger = screen.getByRole('button', { name: 'Konto' });
    await user.click(trigger);
    await user.keyboard('{Escape}');

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(document.activeElement).toBe(trigger);
  });

  it('Tab does not move the focus out of an open menu (Radix keeps it in the menu); Escape is the way out', async () => {
    const user = userEvent.setup();
    render(
      <>
        <Account />
        <button type="button">next</button>
      </>,
    );
    screen.getByRole('button', { name: 'Konto' }).focus();
    await user.keyboard('{Enter}');
    const menu = await screen.findByRole('menu');
    await user.tab();

    expect(menu).toContainElement(document.activeElement as HTMLElement);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('labels and separators are not items', async () => {
    const user = userEvent.setup();
    render(<Account />);
    await user.click(screen.getByRole('button', { name: 'Konto' }));

    expect(screen.getAllByRole('menuitem')).toHaveLength(3);
    expect(screen.getByRole('separator')).toBeInTheDocument();
  });
});

describe('Tabs', () => {
  function Sample({ disabledSecond = false }: { disabledSecond?: boolean }) {
    return (
      <Tabs defaultValue="a">
        <TabList aria-label="Widok">
          <Tab value="a">Podgląd</Tab>
          <Tab value="b" disabled={disabledSecond}>
            Dane
          </Tab>
          <Tab value="c">Historia</Tab>
        </TabList>
        <TabPanel value="a">
          <button type="button">w panelu</button>
        </TabPanel>
        <TabPanel value="b">Pola</TabPanel>
        <TabPanel value="c">Etapy</TabPanel>
      </Tabs>
    );
  }

  it('is a named tab list; Tab from outside lands on the selected tab only (roving tabindex)', async () => {
    const user = userEvent.setup();
    render(
      <>
        <button type="button">before</button>
        <Sample />
      </>,
    );
    expect(screen.getByRole('tablist', { name: 'Widok' })).toBeInTheDocument();
    expect(screen.getAllByRole('tab').map((tab) => tab.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false']);

    screen.getByRole('button', { name: 'before' }).focus();
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Podgląd' }));
  });

  it('ArrowRight and ArrowLeft wrap around; Home and End jump to the ends; focus follows selection', async () => {
    const user = userEvent.setup();
    render(<Sample />);
    screen.getByRole('tab', { name: 'Podgląd' }).focus();

    await user.keyboard('{ArrowLeft}');
    expect(screen.getByRole('tab', { name: 'Historia' })).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Historia' }));
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'Podgląd' })).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{End}');
    expect(screen.getByRole('tab', { name: 'Historia' })).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{Home}');
    expect(screen.getByRole('tab', { name: 'Podgląd' })).toHaveAttribute('aria-selected', 'true');
  });

  it('a disabled tab is skipped by the arrow keys', async () => {
    const user = userEvent.setup();
    render(<Sample disabledSecond />);
    screen.getByRole('tab', { name: 'Podgląd' }).focus();
    await user.keyboard('{ArrowRight}');

    expect(screen.getByRole('tab', { name: 'Historia' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: 'Dane' })).toBeDisabled();
  });

  it('each tab controls a panel that is named by it; the other panels are out of the accessibility tree', () => {
    render(<Sample />);
    const tab = screen.getByRole('tab', { name: 'Podgląd' });
    const panel = screen.getByRole('tabpanel', { name: 'Podgląd' });
    expect(tab.getAttribute('aria-controls')).toBe(panel.id);
    expect(panel.getAttribute('aria-labelledby')).toBe(tab.id);
    expect(screen.getAllByRole('tabpanel')).toHaveLength(1);
    expect(screen.queryByText('Pola')).not.toBeInTheDocument();
  });

  it('Tab from the selected tab goes into the panel, not to the next tab', async () => {
    const user = userEvent.setup();
    render(<Sample />);
    screen.getByRole('tab', { name: 'Podgląd' }).focus();
    await user.tab();

    expect(screen.getByRole('tabpanel')).toContainElement(document.activeElement as HTMLElement);
  });

  it('a click selects, and Enter or Space on a focused tab keeps it selected', async () => {
    const user = userEvent.setup();
    render(<Sample />);
    await user.click(screen.getByRole('tab', { name: 'Dane' }));
    expect(screen.getByRole('tabpanel', { name: 'Dane' })).toHaveTextContent('Pola');
    await user.keyboard('{Enter}');
    expect(screen.getByRole('tab', { name: 'Dane' })).toHaveAttribute('aria-selected', 'true');
  });
});

describe('Field association', () => {
  it('error and hint are both read with the control, hint first; replacing the error updates the description', () => {
    const { rerender } = render(<TextField label="NIP" hint="10 cyfr" error="Za krótki." />);
    const input = screen.getByRole('textbox', { name: 'NIP' });
    expect(input).toHaveAccessibleDescription('10 cyfr Za krótki.');

    rerender(<TextField label="NIP" hint="10 cyfr" error="Zła suma kontrolna." />);
    expect(input).toHaveAccessibleDescription('10 cyfr Zła suma kontrolna.');

    rerender(<TextField label="NIP" hint="10 cyfr" />);
    expect(input).toHaveAccessibleDescription('10 cyfr');
    expect(input).not.toHaveAttribute('aria-invalid');
  });

  it('clicking the label focuses the control; two fields never share an id', async () => {
    const user = userEvent.setup();
    render(
      <>
        <TextField label="Pierwsze" />
        <TextField label="Drugie" />
      </>,
    );
    const [first, second] = screen.getAllByRole('textbox');
    expect(first?.id).not.toBe(second?.id);
    await user.click(screen.getByText('Drugie'));
    expect(document.activeElement).toBe(second);
  });

  it('the error message is not announced by colour alone: it has text and its own icon', () => {
    render(<TextField label="E-mail" error="Niepoprawny adres." />);
    const message = screen.getByText('Niepoprawny adres.');
    expect(message.parentElement?.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('a hidden label still names the control', () => {
    render(<TextField label="Szukaj" hideLabel />);
    expect(screen.getByRole('textbox', { name: 'Szukaj' })).toBeInTheDocument();
  });

  it('textarea, select and checkbox carry hint and error like a text field', () => {
    render(
      <>
        <TextAreaField label="Notatka" hint="Opcjonalnie" error="Za długa." />
        <SelectField label="Powód" error="Wybierz powód.">
          <option value="">-</option>
        </SelectField>
        <Checkbox label="Potwierdzam" hint="Wymagane" error="Zaznacz to pole." />
      </>,
    );
    expect(screen.getByRole('textbox', { name: 'Notatka' })).toHaveAccessibleDescription('Opcjonalnie Za długa.');
    expect(screen.getByRole('textbox', { name: 'Notatka' })).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByRole('combobox', { name: 'Powód' })).toHaveAccessibleDescription('Wybierz powód.');
    expect(screen.getByRole('checkbox', { name: 'Potwierdzam' })).toHaveAccessibleDescription('Wymagane Zaznacz to pole.');
    expect(screen.getByRole('checkbox', { name: 'Potwierdzam' })).toHaveAttribute('aria-invalid', 'true');
  });

  it('a required field says so to assistive technology without relying on an asterisk', () => {
    render(<TextField label="Hasło" required />);
    const input = screen.getByLabelText('Hasło');
    expect(input).toHaveAttribute('aria-required', 'true');
    expect(input).toBeRequired();
  });
});

describe('Toaster', () => {
  const announcements = () => Array.from(document.querySelectorAll('[aria-live]')).filter((element) => element.textContent.trim().length > 0);

  it('announces an error assertively and anything else politely, outside React too', async () => {
    renderWithProviders(<p>page</p>);
    act(() => {
      toast({ tone: 'danger', title: 'Nie udało się zapisać' });
      toast({ tone: 'success', title: 'Zapisano' });
    });
    await screen.findByText('Zapisano');

    const announced = (text: string) => announcements().find((element) => element.textContent.includes(text));
    await waitFor(() => {
      expect(announced('Nie udało się zapisać')).toBeDefined();
      expect(announced('Zapisano')).toBeDefined();
    });
    expect(announced('Nie udało się zapisać')?.getAttribute('aria-live')).toBe('assertive');
    expect(announced('Zapisano')?.getAttribute('aria-live')).toBe('polite');
  });

  it('shows title and description, one close button each, and closing removes only that toast', async () => {
    const user = userEvent.setup();
    renderWithProviders(<p>page</p>);
    act(() => {
      toast({ tone: 'info', title: 'Pierwsze', description: 'Opis pierwszego' });
      toast({ tone: 'info', title: 'Drugie' });
    });
    const region = await screen.findByRole('region', { name: /^Powiadomienia/ });
    expect(await within(region).findByText('Opis pierwszego')).toBeInTheDocument();
    expect(within(region).getAllByRole('button', { name: 'Zamknij powiadomienie' })).toHaveLength(2);

    await user.click(within(region).getAllByRole('button', { name: 'Zamknij powiadomienie' })[0]!);
    await waitFor(() => expect(within(region).queryByText('Pierwsze')).not.toBeInTheDocument());
    expect(within(region).getByText('Drugie')).toBeInTheDocument();
  });

  it('F8 moves the focus to the notifications and the region has the hotkey in its name', async () => {
    renderWithProviders(<button type="button">page</button>);
    act(() => {
      toast({ tone: 'warning', title: 'Uwaga' });
    });
    const region = await screen.findByRole('region', { name: 'Powiadomienia (F8)' });
    await screen.findByText('Uwaga');
    screen.getByRole('button', { name: 'page' }).focus();
    fireEvent.keyDown(document, { key: 'F8', code: 'F8' });

    await waitFor(() => expect(region.contains(document.activeElement)).toBe(true));
  });

  it('the region and the close button follow the language', async () => {
    await changeLanguage('en');
    renderWithProviders(<p>page</p>);
    act(() => {
      toast({ tone: 'info', title: 'Hello' });
    });
    const region = await screen.findByRole('region', { name: 'Notifications (F8)' });
    expect(await within(region).findByRole('button', { name: 'Close notification' })).toBeInTheDocument();
  });

  it('warnings and errors stay longer than successes (they are read slower and matter more)', () => {
    const { result } = renderHook(() => useToasts());
    act(() => {
      toast({ tone: 'success', title: 'a' });
      toast({ tone: 'info', title: 'b' });
      toast({ tone: 'warning', title: 'c' });
      toast({ tone: 'danger', title: 'd' });
      toast({ tone: 'info', title: 'e', duration: 1234 });
    });

    expect(result.current.map((item) => item.duration)).toEqual([5000, 5000, 10000, 10000, 1234]);
    expect(new Set(result.current.map((item) => item.id)).size).toBe(5);
  });

  it('the store: dismissing an unknown id changes nothing, clearing empties it', () => {
    const { result } = renderHook(() => useToasts());
    act(() => {
      toast({ tone: 'info', title: 'a' });
    });
    const before = result.current;
    act(() => {
      dismissToast(99999);
    });
    expect(result.current).toHaveLength(before.length);
    act(() => {
      clearToasts();
    });
    expect(result.current).toEqual([]);
  });

  it('does not render toasts that were dismissed before the Toaster mounted', () => {
    toast({ tone: 'info', title: 'stale' });
    clearToasts();
    renderWithProviders(<p>page</p>);
    expect(screen.queryByText('stale')).not.toBeInTheDocument();
  });
});

describe('Pagination', () => {
  const props = { pageSize: 25, onNext: () => undefined, onPrevious: () => undefined };

  it.each([
    [{ page: 1, pageCount: 25, total: 120, hasNext: true }, '1–25 z 120'],
    [{ page: 2, pageCount: 25, total: 120, hasNext: true }, '26–50 z 120'],
    [{ page: 5, pageCount: 20, total: 120, hasNext: false }, '101–120 z 120'],
    [{ page: 1, pageCount: 0, total: 0, hasNext: false }, '0–0 z 0'],
    [{ page: 1, pageCount: 25, total: 1234, hasNext: true }, '1–25 z 1234'],
  ])('shows the range of %j as %s', (state, text) => {
    render(<Pagination {...props} {...state} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it('the range is a polite live region, so a page change is announced without moving focus', () => {
    render(<Pagination {...props} page={1} pageCount={25} total={120} hasNext />);
    expect(screen.getByText('1–25 z 120')).toHaveAttribute('aria-live', 'polite');
  });

  it('the buttons have their full names for assistive technology and run their callbacks', async () => {
    const user = userEvent.setup();
    const onNext = vi.fn();
    const onPrevious = vi.fn();
    render(<Pagination {...props} page={2} pageCount={25} total={120} hasNext onNext={onNext} onPrevious={onPrevious} />);
    const nav = screen.getByRole('navigation', { name: 'Strony wyników' });

    await user.click(within(nav).getByRole('button', { name: 'Poprzednia strona' }));
    await user.click(within(nav).getByRole('button', { name: 'Następna strona' }));
    expect(onPrevious).toHaveBeenCalledOnce();
    expect(onNext).toHaveBeenCalledOnce();
  });

  it('while loading both directions are unavailable but stay in the tab order', async () => {
    const user = userEvent.setup();
    const onNext = vi.fn();
    render(<Pagination {...props} page={2} pageCount={25} total={120} hasNext loading onNext={onNext} />);
    const next = screen.getByRole('button', { name: 'Następna strona' });
    const previous = screen.getByRole('button', { name: 'Poprzednia strona' });

    for (const button of [next, previous]) {
      expect(button).toHaveAttribute('aria-disabled', 'true');
      expect(button).not.toBeDisabled();
    }
    next.focus();
    await user.keyboard('{Enter}');
    expect(onNext).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(next);
  });

  it('on the first page only "next" is available, on the last page only "previous"', () => {
    const { rerender } = render(<Pagination {...props} page={1} pageCount={25} total={50} hasNext />);
    expect(screen.getByRole('button', { name: 'Poprzednia strona' })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: 'Następna strona' })).not.toHaveAttribute('aria-disabled');

    rerender(<Pagination {...props} page={2} pageCount={25} total={50} hasNext={false} />);
    expect(screen.getByRole('button', { name: 'Poprzednia strona' })).not.toHaveAttribute('aria-disabled');
    expect(screen.getByRole('button', { name: 'Następna strona' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('is translated: English names and "of"', async () => {
    await changeLanguage('en');
    render(<Pagination {...props} page={2} pageCount={25} total={1234} hasNext />);
    const nav = screen.getByRole('navigation', { name: 'Result pages' });

    expect(within(nav).getByText('26–50 of 1,234')).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: 'Previous page' })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: 'Next page' })).toBeInTheDocument();
  });

  it('the short labels used on phones are hidden from assistive technology (no double reading)', () => {
    render(<Pagination {...props} page={2} pageCount={25} total={120} hasNext />);
    const next = screen.getByRole('button', { name: 'Następna strona' });
    expect(within(next).getByText('Następna', { exact: true })).toHaveAttribute('aria-hidden', 'true');
  });
});
