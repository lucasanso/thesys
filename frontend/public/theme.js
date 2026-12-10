try {
  const theme = localStorage.getItem('thesys-theme')
  if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme
} catch {
  // The system theme is the default when browser storage is unavailable.
}
