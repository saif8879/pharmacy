import { useState } from 'react'
import { Check, Copy, KeyRound, MessageCircle, Send } from 'lucide-react'
import { useWrite } from './api'
import { usePlatformApi, usePlatformWrite } from './platform-api'
import { PlatformSwitch } from './platform-controls'
import { Badge, Button, ErrorLine, Field, Input, Loading } from './ui'

type Config = {
  phone_number_id: string; waba_id: string; has_access_token: boolean; has_verify_token: boolean;
  is_enabled: boolean; auto_send_invoice: boolean; refill_reminder_days: number; template_language: string;
  invoice_template: string | null; refill_template: string | null; payment_due_template: string | null; webhook_path: string;
}
export function WhatsAppSettings({ tenantId }: { tenantId: string }) {
  const settingsPath = `/tenants/${tenantId}/whatsapp`
  const settings = usePlatformApi<Config>(settingsPath)
  if (settings.isPending) return <Loading />
  if (!settings.data) return <ErrorLine error={settings.error} />
  return <WhatsAppForm key={tenantId} initial={settings.data} settingsPath={settingsPath} />
}

function WhatsAppForm({ initial, settingsPath }: { initial: Config; settingsPath: string }) {
  const [config, setConfig] = useState(initial)
  const [connected, setConnected] = useState(initial.is_enabled)
  const [accessToken, setAccessToken] = useState('')
  const [verifyToken, setVerifyToken] = useState('')
  const [to, setTo] = useState('')
  const [testTemplate, setTestTemplate] = useState('hello_world')
  const [status, setStatus] = useState('')
  const [clipboardError, setClipboardError] = useState<unknown>()
  const save = usePlatformWrite<Config>()
  const test = usePlatformWrite()
  const reminders = usePlatformWrite<{ queued: number }>()
  const hook = new URL(config.webhook_path, window.location.origin).href
  const set = <K extends keyof Config>(key: K, value: Config[K]) => setConfig(current => ({ ...current, [key]: value }))

  return <div className="platform-whatsapp stack">
    <div className="platform-card-heading"><div><h2>WhatsApp Cloud API</h2><p>Connect this pharmacy’s Meta account and manage automated messages.</p></div>
      <Badge value={connected ? 'Connection enabled' : 'Connection off'} tone={connected ? 'green' : 'gray'} />
    </div>
    <div className="platform-webhook">
      <div className="platform-webhook-info"><Field label="Webhook URL"><Input readOnly value={hook} onFocus={event => event.currentTarget.select()} /></Field>
        <p className="platform-field-hint">Use this URL when setting up the webhook in your Meta app.</p></div>
      <Button onClick={() => {
        setClipboardError(null)
        void (async () => { await navigator.clipboard.writeText(hook); setStatus('Webhook URL copied.') })().catch(setClipboardError)
      }}><Copy size={16} aria-hidden /> Copy URL</Button>
    </div>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      setStatus('')
      const { has_access_token, has_verify_token, webhook_path, ...fields } = config
      save.mutate({ path: settingsPath, method: 'PUT', body: {
        ...fields, access_token: accessToken || undefined, verify_token: verifyToken || undefined,
      } }, { onSuccess: saved => { setConfig(saved); setConnected(saved.is_enabled); setAccessToken(''); setVerifyToken(''); setStatus('WhatsApp settings saved.') } })
    }}>
      <fieldset className="platform-fieldset"><legend><KeyRound size={16} aria-hidden /> Meta credentials</legend><div className="form-grid">
        <Field label="Phone Number ID" required><Input inputMode="numeric" required pattern="[0-9]+" value={config.phone_number_id} onChange={event => set('phone_number_id', event.target.value)} /></Field>
        <Field label="WABA ID" required><Input inputMode="numeric" required pattern="[0-9]+" value={config.waba_id} onChange={event => set('waba_id', event.target.value)} /></Field>
        <Field label="Access Token"><Input type="password" autoComplete="new-password" required={!config.has_access_token} placeholder={config.has_access_token ? 'Stored · enter to replace' : undefined} value={accessToken} onChange={event => setAccessToken(event.target.value)} /></Field>
        <Field label="Verify Token"><Input type="password" autoComplete="new-password" minLength={16} required={!config.has_verify_token} placeholder={config.has_verify_token ? 'Stored · enter to replace' : undefined} value={verifyToken} onChange={event => setVerifyToken(event.target.value)} /></Field>
      </div></fieldset>
      <fieldset className="platform-fieldset"><legend><MessageCircle size={16} aria-hidden /> Templates & reminders</legend><div className="form-grid">
        <Field label="Invoice template"><Input value={config.invoice_template ?? ''} onChange={event => set('invoice_template', event.target.value || null)} /></Field>
        <Field label="Template language"><Input required placeholder="en_US" value={config.template_language} onChange={event => set('template_language', event.target.value)} /></Field>
        <Field label="Refill reminder template"><Input value={config.refill_template ?? ''} onChange={event => set('refill_template', event.target.value || null)} /></Field>
        <Field label="Refill interval (days)"><Input type="number" min="1" max="365" required value={config.refill_reminder_days || ''} onChange={event => set('refill_reminder_days', Number(event.target.value))} /></Field>
        <Field label="Payment due template"><Input value={config.payment_due_template ?? ''} onChange={event => set('payment_due_template', event.target.value || null)} /></Field>
      </div></fieldset>
      <div className="platform-toggle-grid">
        <PlatformSwitch title="Enable WhatsApp" detail="The WhatsApp feature flag must also be enabled." checked={config.is_enabled} onChange={value => set('is_enabled', value)} />
        <PlatformSwitch title="Auto-send invoices" detail="Send completed invoices to customers who have opted in." checked={config.auto_send_invoice} onChange={value => set('auto_send_invoice', value)} />
      </div>
      <ErrorLine error={save.error} />
      <div className="form-actions"><Button type="submit" variant="primary" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save WhatsApp settings'}</Button></div>
    </form>
    <form className="platform-test-connection stack" onSubmit={event => {
      event.preventDefault()
      setStatus('')
      test.mutate({ path: settingsPath + '/test', body: { to: to.trim(), template: testTemplate, language: config.template_language } }, {
        onSuccess: () => setStatus('Meta accepted the test message.'),
      })
    }}>
      <div><h3>Test connection</h3><p className="platform-subtle">Save the configuration before sending a test message.</p></div>
      <div className="form-grid">
        <Field label="Test recipient"><Input type="tel" required placeholder="+919876543210" value={to} onChange={event => setTo(event.target.value)} /></Field>
        <Field label="Test message template"><Input required value={testTemplate} onChange={event => setTestTemplate(event.target.value)} /></Field>
      </div>
      <ErrorLine error={test.error ?? reminders.error} />
      <div className="actions"><Button type="submit" disabled={test.isPending || !config.has_access_token}><Send size={16} aria-hidden /> {test.isPending ? 'Sending…' : 'Send test message'}</Button>
        <Button disabled={reminders.isPending || !connected} onClick={() => {
          setStatus('')
          reminders.mutate({ path: settingsPath + '/reminders' }, {
            onSuccess: result => setStatus(`${result.queued} reminders queued.`),
          })
        }}>Queue eligible reminders</Button></div>
    </form>
    <ErrorLine error={clipboardError} />
    {status && <p className="platform-info" role="status"><Check size={17} aria-hidden />{status}</p>}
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
