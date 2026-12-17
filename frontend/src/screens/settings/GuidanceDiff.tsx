/**
 * Readable guidance diff (canvas R2-guidance.dc.html). Lines carry explicit
 * +/- signs and the added/removed colours, so meaning never rests on colour
 * alone. Context lines stay muted; the block is monospace like the design.
 */

interface GuidanceDiffProps {
  diffText: string;
}

export function GuidanceDiff({ diffText }: GuidanceDiffProps) {
  const lines = diffText.split('\n');
  return (
    <div className="settings__diff" data-testid="guidance-diff">
      {lines.map((line, index) => {
        const isAdd = line.startsWith('+');
        const isRemove = line.startsWith('-');
        const classes = ['settings__diff-line'];
        if (isAdd) classes.push('settings__diff-line--add');
        if (isRemove) classes.push('settings__diff-line--remove');
        const sign = isAdd ? '+' : isRemove ? '−' : ' ';
        const spoken = isAdd ? 'Added: ' : isRemove ? 'Removed: ' : '';
        const stripped =
          line.startsWith('+') || line.startsWith('-') || line.startsWith(' ')
            ? line.slice(1)
            : line;
        return (
          <div className={classes.join(' ')} key={String(index)}>
            <span className="settings__diff-sign" aria-hidden="true">
              {sign}
            </span>
            <span className="settings__diff-text">
              {spoken !== '' ? <span className="settings__visually-hidden">{spoken}</span> : null}
              {stripped}
            </span>
          </div>
        );
      })}
    </div>
  );
}
