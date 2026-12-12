import { useState } from 'react'
import { CheckCircle2, ChevronRight } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { useWrite, type Branch, type Profile } from './api'
import { asRow, asText, Button, ErrorLine, Field, Input, PageTitle } from './ui'

export function PharmacyForm({ profile, mode }: { profile: Profile; mode: 'wizard' | 'profile' | 'taxes' | 'printers' }) {
  const navigate = useNavigate()
  const wizard = mode === 'wizard'
  const defaultId = asText(profile.tenant.settings.default_branch_id)
  const branch = (profile.branches.find(row => row.id === defaultId) ?? profile.branches[0]) as Branch | undefined
  const config = asRow(branch?.printer_config)
  const existingTax = asRow(profile.tenant.settings.tax)
  const tenant = profile.tenant
  const [name, setName] = useState(tenant.name)
  const [branchName, setBranchName] = useState(branch?.name ?? '')
  const [address, setAddress] = useState(tenant.address ?? '')
  const [branchAddress, setBranchAddress] = useState(asText(branch?.address))
  const [contact, setContact] = useState(tenant.owner_contact ?? '')
  const [gst, setGst] = useState(tenant.gst_number ?? '')
  const [tax, setTax] = useState(Boolean(existingTax.gst_enabled ?? true))
  const [rate, setRate] = useState(asText(existingTax.default_gst_rate ?? 0))
  const [paper, setPaper] = useState(asText(config.paper) || 'A4')
  const [device, setDevice] = useState(asText(config.device))
  const [step, setStep] = useState(0)
  const [saved, setSaved] = useState(false)
  const write = useWrite()
  const showProfile = mode === 'profile' || wizard && step === 0
  const showTaxes = mode === 'taxes' || wizard && step === 1
  const showPrinters = mode === 'printers' || wizard && step === 2
  const steps = ['Pharmacy and branch', 'Tax details', 'Printer preference']
  return <div className={wizard ? 'wizard stack' : 'stack'}>
    {wizard && <><PageTitle title="Set up your pharmacy" description="Confirm the details your team will use at the counter." /><ol className="wizard-steps">
      {steps.map((title, index) => <li key={title} aria-current={index === step ? 'step' : undefined}><span>{index < step ? <CheckCircle2 size={16} /> : index + 1}</span>{title}</li>)}</ol></>}
    <form className={wizard ? 'panel stack' : 'stack'} onSubmit={event => {
      event.preventDefault()
      if (wizard && step < 2) { setStep(step + 1); return }
      setSaved(false)
      const body = {
        ...(showProfile || wizard ? { name, address: address || null, owner_contact: contact || null } : {}),
        ...(showTaxes || wizard ? { gst_number: gst || null, tax_settings: { ...existingTax, gst_enabled: tax, default_gst_rate: Number(rate) } } : {}),
        ...(showProfile || showPrinters || wizard ? { default_branch: {
          ...(showProfile || wizard ? { name: branchName, address: branchAddress || null } : {}),
          ...(showPrinters || wizard ? { printer_config: { ...config, paper, device } } : {}),
        } } : {}),
      }
      write.mutate({ path: '/tenant/onboarding', method: 'PATCH', body }, { onSuccess: () => {
        setSaved(true)
        if (wizard) navigate(`/${tenant.pharmcode}`, { replace: true })
      } })
    }}>
      <h2>{showProfile ? 'Pharmacy profile' : showTaxes ? 'Taxes & billing' : 'Devices & printers'}</h2>
      {showProfile && <div className="form-grid">
        <Field label="Pharmacy name" required><Input required maxLength={255} value={name} onChange={event => setName(event.target.value)} /></Field>
        <Field label="Default branch name" required><Input required maxLength={255} value={branchName} onChange={event => setBranchName(event.target.value)} /></Field>
        <Field label="Pharmacy address"><textarea className="input" rows={3} value={address} onChange={event => setAddress(event.target.value)} /></Field>
        <Field label="Default branch address"><textarea className="input" rows={3} value={branchAddress} onChange={event => setBranchAddress(event.target.value)} /></Field>
        <Field label="Owner contact"><Input maxLength={50} value={contact} onChange={event => setContact(event.target.value)} /></Field>
      </div>}
      {showTaxes && <div className="form-grid"><Field label="GST number"><Input maxLength={50} value={gst} onChange={event => setGst(event.target.value)} /></Field>
        <Field label="Default GST rate (%)"><Input type="number" min={0} max={100} step="0.01" value={rate} onChange={event => setRate(event.target.value)} /></Field>
        <label className="check"><input type="checkbox" checked={tax} onChange={event => setTax(event.target.checked)} /> GST enabled</label>
      </div>}
      {showPrinters && <div className="form-grid"><Field label="Default branch paper size"><select className="input" value={paper} onChange={event => setPaper(event.target.value)}><option value="A4">A4</option><option value="thermal">Thermal 80 mm</option></select></Field><Field label="Printer name"><Input value={device} onChange={event => setDevice(event.target.value)} placeholder="Optional" /></Field></div>}
      <ErrorLine error={write.error} />{saved && <p className="notice" role="status">Changes saved.</p>}
      <div className="form-actions">{wizard && step > 0 && <Button onClick={() => setStep(step - 1)}>Back</Button>}
        <Button variant="primary" type="submit" disabled={write.isPending}>{wizard ? step === 2 ? 'Finish setup' : 'Continue' : 'Save changes'}{wizard && step < 2 && <ChevronRight size={17} />}</Button></div>
    </form>
  </div>
}
