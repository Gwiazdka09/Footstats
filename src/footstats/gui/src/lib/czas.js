const STREFA = 'Europe/Warsaw';

/**
 * Start meczu z oferty Bzzoiro w czasie polskim, np. "24.12, 21:00".
 *
 * `data` i `godzina` to wycinki stempla UTC — pokazane wprost przesuwały mecz o 1-2 h,
 * a późny wieczór także o dzień. Stempel bez strefy traktujemy jak UTC (tak samo
 * robi backend w `moment_meczu`). Bez godziny pokazujemy samą datę, nie zgadujemy.
 */
export const startMeczu = ({ data, godzina, data_full: pelna }) => {
  const iso = pelna && pelna.includes('T') ? pelna : (data && godzina ? `${data}T${godzina}` : null);
  if (iso) {
    const moment = new Date(/(Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : `${iso}Z`);
    if (!Number.isNaN(moment.getTime())) {
      return moment.toLocaleString('pl-PL', {
        timeZone: STREFA, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
      });
    }
  }
  return data ? `${data.slice(8, 10)}.${data.slice(5, 7)}` : '';
};
