// File URLs only. The browser requests one local flag when the IP is visible.
const flags = import.meta.glob('/node_modules/flag-icons/flags/4x3/*.svg', {
  eager: true, import: 'default', query: '?url&no-inline',
})

export function CountryFlag({ code }) {
  if (typeof code !== 'string' || !/^[A-Z]{2}$/.test(code) || ['XX', 'ZZ'].includes(code)) return null
  const src = flags['/node_modules/flag-icons/flags/4x3/' + code.toLowerCase() + '.svg']
  if (!src) return null
  const name = typeof Intl.DisplayNames === 'function'
    ? new Intl.DisplayNames(undefined, { type: 'region' }).of(code)
    : code
  return <img className="mr-1.5 inline-block rounded-xs align-middle" src={src}
    alt={name} title={name} width={16} height={12} />
}
