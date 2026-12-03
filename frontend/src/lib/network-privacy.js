// Consume a whole URL so credentials, path segments and query strings stay hidden.
const candidates = /(?:\b[a-z][a-z0-9+.-]*:\/\/[^\s"'<>]+)|(?:\[[\da-f:.]+(?:%[\w.-]+)?\](?::\d+)?(?:[/?#][^\s"\x27<>]*)?)|(?:[\da-f]*:[\da-f:.]+(?:%[\w.-]+)?)|(?:\b(?:\d{1,3}\.){3}\d{1,3}\b(?::\d+)?(?:[/?#][^\s"\x27<>]*)?)/gi

function isAddress(value) {
  if (value.includes('://')) return true
  const bare = value.startsWith('[') ? value.slice(1, value.indexOf(']')) : value
  const address = bare.split(/[/?#%]/)[0].replace(/[.,]$/, '')
  if (address.includes(':') && !/^\d+\.\d+\.\d+\.\d+:\d+$/.test(address)) {
    try {
      return Boolean(new URL('http://[' + address + ']').hostname)
    } catch {
      return false
    }
  }
  return address.split(':')[0].split('.').every(octet => Number(octet) <= 255)
}

export function maskNetworkText(text) {
  if (typeof text !== 'string') return text
  return text.replace(candidates, value => isAddress(value) ? '[hidden endpoint]' : value)
}
