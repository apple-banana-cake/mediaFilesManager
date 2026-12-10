// Shared by the settings recorder and the isolated Chrome content script.
function captureKeyCombination(event) {
  if (event.isComposing || event.getModifierState('AltGraph')) return '';
  const modifiers = [];
  if (event.ctrlKey) modifiers.push('Ctrl');
  if (event.shiftKey) modifiers.push('Shift');
  if (event.altKey) modifiers.push('Alt');
  if (event.metaKey) modifiers.push('Meta');
  if (!modifiers.length) return '';
  const code = event.code;
  let key = event.key;
  if (/^Digit[0-9]$/.test(code)) key = code.slice(5);
  else if (/^[a-z0-9]$/i.test(key)) key = key.toUpperCase();
  else if (/^Key[A-Z]$/.test(code)) key = code.slice(3);
  else if (key === ' ') key = 'Space';
  else if (!/^(F([1-9]|1[0-2])|Enter|Tab|Escape|Space|Backspace|Delete|Insert|Home|End|PageUp|PageDown|Arrow(Up|Down|Left|Right))$/.test(key)) return '';
  return [...modifiers, key].join('+');
}
