import { useState } from 'react'
import { Copy, MessageCircle, Send } from 'lucide-react'
import { useApi, useWrite } from './api'
import { Button, ErrorLine, Field, Input, Loading } from './ui'

type Config = {
  phone_number_id: string; waba_id: string; has_access_token: boolean; has_verify_token: boolean;
  is_enabled: boolean; auto_send_invoice: boolean; refill_reminder_days: number; template_language: string;
  invoice_template: string | null; refill_template: string | null; payment_due_template: string | null; webhook_path: string;
}
const settingsPath = '/settings/whatsapp'

export function WhatsAppSettings() {
  const settings = useApi<Config>(settingsPath)
  if (settings.isPending) return <Loading />
  if (!settings.data) return <ErrorLine error={settings.error} />
  return <WhatsAppForm initial={settings.data} />
}

function WhatsAppForm({ initial }: { initial: Config }) {
  const [config, setConfig] = useState(initial)
  const [accessToken, setAccessToken] = useState('')
  const [verifyToken, setVerifyToken] = useState('')
  const [to, setTo] = useState('')
  const [testTemplate, setTestTemplate] = useState('hello_world')
  const [status, setStatus] = useState('')
  const [clipboardError, setClipboardError] = useState<unknown>()
  const save = useWrite<Config>()
  const test = useWrite()
  const reminders = useWrite<{ queued: number }>()
  const hook = new URL(config.webhook_path, window.location.origin).href
  const set = <K extends keyof Config>(key: K, value: Config[K]) => setConfig(current => ({ ...current, [key]: value }))

  return <div className="stack">
    <h2>WhatsApp Cloud API</h2>
    <div className="flex flex-wrap items-end gap-2">
      <div className="grow"><Field label="Webhook URL"><Input readOnly value={hook} /></Field></div>
      <Button onClick={() => {
        setClipboardError(null)
        void (async () => { await navigator.clipboard.writeText(hook); setStatus('Webhook URL copied.') })().catch(setClipboardError)
      }}><Copy size={16} /> Copy URL</Button>
    </div>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      setStatus('')
      const { has_access_token, has_verify_token, webhook_path, ...fields } = config
      save.mutate({ path: settingsPath, method: 'PUT', body: {
        ...fields, access_token: accessToken || undefined, verify_token: verifyToken || undefined,
      } }, { onSuccess: saved => { setConfig(saved); setAccessToken(''); setVerifyToken(''); setStatus('WhatsApp settings saved.') } })
    }}>
      <div className="form-grid">
        <Field label="Phone Number ID" required><Input inputMode="numeric" required pattern="[0-9]+" value={config.phone_number_id} onChange={event => set('phone_number_id', event.target.value)} /></Field>
        <Field label="WABA ID" required><Input inputMode="numeric" required pattern="[0-9]+" value={config.waba_id} onChange={event => set('waba_id', event.target.value)} /></Field>
        <Field label="Access Token"><Input type="password" autoComplete="new-password" required={!config.has_access_token} placeholder={config.has_access_token ? 'Stored · enter to replace' : undefined} value={accessToken} onChange={event => setAccessToken(event.target.value)} /></Field>
        <Field label="Verify Token"><Input type="password" autoComplete="new-password" minLength={16} required={!config.has_verify_token} placeholder={config.has_verify_token ? 'Stored · enter to replace' : undefined} value={verifyToken} onChange={event => setVerifyToken(event.target.value)} /></Field>
        <Field label="Invoice template"><Input value={config.invoice_template ?? ''} onChange={event => set('invoice_template', event.target.value || null)} /></Field>
        <Field label="Template language"><Input required placeholder="en_US" value={config.template_language} onChange={event => set('template_language', event.target.value)} /></Field>
        <Field label="Refill reminder template"><Input value={config.refill_template ?? ''} onChange={event => set('refill_template', event.target.value || null)} /></Field>
        <Field label="Refill interval (days)"><Input type="number" min="1" max="365" required value={config.refill_reminder_days || ''} onChange={event => set('refill_reminder_days', Number(event.target.value))} /></Field>
        <Field label="Payment due template"><Input value={config.payment_due_template ?? ''} onChange={event => set('payment_due_template', event.target.value || null)} /></Field>
      </div>
      <div className="flex flex-wrap gap-4">
        <label className="flex items-center gap-2"><input type="checkbox" checked={config.is_enabled} onChange={event => set('is_enabled', event.target.checked)} /> Enable WhatsApp</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={config.auto_send_invoice} onChange={event => set('auto_send_invoice', event.target.checked)} /> Auto-send invoices</label>
      </div>
      <div className="actions"><Button type="submit" variant="primary" disabled={save.isPending}>Save WhatsApp settings</Button></div>
    </form>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      setStatus('')
      test.mutate({ path: settingsPath + '/test', body: { to: to.trim(), template: testTemplate, language: config.template_language } }, {
        onSuccess: () => setStatus('Meta accepted the test message.'),
      })
    }}>
      <h3>Test connection</h3>
      <div className="form-grid">
        <Field label="Test recipient"><Input type="tel" required placeholder="+919876543210" value={to} onChange={event => setTo(event.target.value)} /></Field>
        <Field label="Test message template"><Input required value={testTemplate} onChange={event => setTestTemplate(event.target.value)} /></Field>
      </div>
      <div className="actions"><Button type="submit" disabled={test.isPending}><Send size={16} /> Send test message</Button>
        <Button disabled={reminders.isPending} onClick={() => {
          setStatus('')
          reminders.mutate({ path: settingsPath + '/reminders' }, {
            onSuccess: result => setStatus(`${result.queued} reminders queued.`),
          })
        }}>Queue eligible reminders</Button></div>
    </form>
    <ErrorLine error={save.error ?? test.error ?? reminders.error ?? clipboardError} />
    {status && <p className="notice" role="status">{status}</p>}
  </div>
}

export function ShareOnWhatsApp({ saleId }: { saleId: string }) {
  const share = useWrite()
  return <div className="grid gap-1">
    <Button variant="primary" disabled={share.isPending} onClick={event => {
      event.stopPropagation()
      share.mutate({ path: `/sales/${saleId}/share-whatsapp` })
    }}><MessageCircle size={17} /> {share.isPending ? 'Sharing…' : 'Share on WhatsApp'}</Button>
    <ErrorLine error={share.error} />
    {share.isSuccess && <small role="status" className="text-brand-deep">Accepted by WhatsApp</small>}
  </div>
}
