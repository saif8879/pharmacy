export function PlatformSwitch({ title, detail, checked, onChange }: {
  title: string; detail: string; checked: boolean; onChange: (checked: boolean) => void;
}) {
  return <label className="platform-toggle">
    <span><strong>{title}</strong><small>{detail}</small></span>
    <input type="checkbox" role="switch" aria-label={title} checked={checked} onChange={event => onChange(event.target.checked)} />
  </label>
}
