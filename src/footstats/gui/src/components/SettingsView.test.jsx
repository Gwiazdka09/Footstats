import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import SettingsView from './SettingsView';

describe('SettingsView', () => {
  it('blad /auth/me daje komunikat zamiast cichego pustego konta', async () => {
    const apiFetch = vi.fn().mockRejectedValue(new Error('boom'));
    render(<SettingsView status={{ bankroll: 100 }} apiFetch={apiFetch} user="jan" onLogout={vi.fn()} />);
    expect(await screen.findByText(/Nie udało się pobrać danych konta/)).toBeInTheDocument();
  });

  it('status = null pokazuje kreski przy saldzie i ROI', async () => {
    const apiFetch = vi.fn().mockResolvedValue({ username: 'jan', email: 'j@x.pl' });
    const { container } = render(
      <SettingsView status={null} apiFetch={apiFetch} user="jan" onLogout={vi.fn()} />
    );
    await screen.findByText('j@x.pl');
    expect(container.textContent).not.toMatch(/undefined|NaN/);
    expect(screen.getByText('ROI').nextElementSibling).toHaveTextContent('—');
    expect(screen.getByText('Balans').nextElementSibling).toHaveTextContent('—');
  });
});

describe('zmiana hasla', () => {
  it('podmienia token, bo backend uniewaznia stary', async () => {
    const apiFetch = vi.fn((s) => Promise.resolve(
      s === '/auth/change-password' ? { ok: true, access_token: 'nowy' } : { username: 'jan', email: 'j@x.pl' }
    ));
    const onAccountUpdate = vi.fn();
    const { container } = render(<SettingsView status={{ bankroll: 1 }} apiFetch={apiFetch} user="jan" onLogout={vi.fn()} onAccountUpdate={onAccountUpdate} />);
    await screen.findByText('j@x.pl');
    container.querySelectorAll('input[type="password"]').forEach((pole) => (
      fireEvent.change(pole, { target: { value: 'dlugie-haslo-1' } })
    ));
    fireEvent.click(screen.getByRole('button', { name: /mień hasło/ }));
    await screen.findByText('Hasło zmienione!');
    expect(onAccountUpdate).toHaveBeenCalledWith({ access_token: 'nowy', username: 'jan' });
  });
});
