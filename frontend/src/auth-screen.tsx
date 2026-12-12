import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ArrowRight, Boxes, Cross, ReceiptText, ShieldCheck } from 'lucide-react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api, signIn } from './api'
import { Button, ErrorLine, Field, Input } from './ui'

export function Brand() {
  return <div className="brand"><span className="brand-mark"><Cross size={21} strokeWidth={2.6} /></span><span>Pharmacy<small>Cloud</small></span></div>
}

export function Entry({ signup = false }: { signup?: boolean }) {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const [form, setForm] = useState({ pharmcode: params.get('tenant') ?? '', email: '', password: '', full_name: '', pharmacy_name: '', branch_name: 'Main Branch' })
  const update = (key: keyof typeof form, value: string) => setForm({ ...form, [key]: value })
  const mutation = useMutation({
    mutationFn: () => api<{ access_token: string; refresh_token: string }>(signup ? '/auth/signup' : '/auth/login', {
      method: 'POST', anonymous: true,
      body: signup ? { ...form, pharmcode: form.pharmcode.trim().toLowerCase() } : { pharmcode: form.pharmcode.trim().toLowerCase(), email: form.email, password: form.password },
    }),
    onSuccess: tokens => { signIn(tokens); navigate(`/${form.pharmcode.trim().toLowerCase()}${signup ? '/onboarding' : ''}`, { replace: true }) },
  })
  return <main className="entry-layout">
    <section className="entry-aside">
      <Brand />
      <div><div className="entry-emblem"><ReceiptText size={52} strokeWidth={1.3} /><span><Boxes size={23} /></span></div>
        <h1>Your pharmacy,<br />one workspace.</h1><p>Run the counter, track inventory and manage daily accounts from Pharmacy Cloud.</p></div>
      <div className="entry-secure"><ShieldCheck size={19} /> Private workspace for each pharmacy</div>
    </section>
    <section className="entry-content">
      <div className="entry-card stack"><div className="entry-brand-mobile"><Brand /></div>
        <div><h2>{signup ? 'Create your pharmacy' : 'Sign in to your pharmacy'}</h2><p>{signup ? 'Set up your workspace and owner account.' : 'Enter your pharmacy code and account details.'}</p></div>
        <form className="stack" onSubmit={event => { event.preventDefault(); mutation.mutate() }}>
          {signup && <><Field label="Pharmacy name" required><Input required autoComplete="organization" value={form.pharmacy_name} onChange={event => update('pharmacy_name', event.target.value)} /></Field>
            <Field label="Branch name" required><Input required value={form.branch_name} onChange={event => update('branch_name', event.target.value)} /></Field>
            <Field label="Your name" required><Input required autoComplete="name" value={form.full_name} onChange={event => update('full_name', event.target.value)} /></Field></>}
          <Field label="Pharmacy code" required><Input required autoCapitalize="none" autoComplete="organization-title" maxLength={64} pattern="[A-Za-z0-9]+(?:\x2D[A-Za-z0-9]+)*" value={form.pharmcode} onChange={event => update('pharmcode', event.target.value)} placeholder="e.g. care-pharmacy" /></Field>
          <Field label="Email address" required><Input required autoComplete="username" type="email" value={form.email} onChange={event => update('email', event.target.value)} /></Field>
          <Field label="Password" required><Input required minLength={signup ? 8 : 1} maxLength={128} type="password" autoComplete={signup ? 'new-password' : 'current-password'} value={form.password} onChange={event => update('password', event.target.value)} /></Field>
          <ErrorLine error={mutation.error} /><Button variant="primary" type="submit" className="w-full" disabled={mutation.isPending}>{mutation.isPending ? 'Please wait…' : signup ? 'Create workspace' : 'Sign in'}<ArrowRight size={17} /></Button>
        </form>
        <p className="text-sm">{signup ? 'Already have an account?' : 'New to Pharmacy Cloud?'} <Link className="text-link" to={signup ? '/login' : '/signup'}>{signup ? 'Sign in' : 'Create a pharmacy'}</Link></p>
      </div>
    </section>
  </main>
}
