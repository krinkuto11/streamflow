import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, Search } from 'lucide-react'
import { Input } from '@/components/ui/input.jsx'
import { operatorHelpDetailTopics } from '@/lib/operator-help-content.js'
import { searchSettings, settingCatalog } from '@/lib/settings-navigation.js'

const catalog = settingCatalog(operatorHelpDetailTopics)

export default function SettingsSearch() {
  const [query, setQuery] = useState('')
  const matches = searchSettings(catalog, query)
  return <div className="space-y-2">
    <div className="relative">
      <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-muted-foreground" />
      <Input type="search" aria-label="Search settings" className="h-10 pl-9"
        placeholder="Search settings, profiles and checks" value={query} onChange={event => setQuery(event.target.value)}
        onKeyDown={event => { if (event.key === 'Escape') setQuery('') }} />
    </div>
    {query.trim() && <div className="rounded-lg border bg-card p-2 text-sm">
      <p className="px-2 py-1 text-muted-foreground" role="status">{matches.length ? matches.length + ' matching settings' : 'No settings found. Try a shorter search.'}</p>
      <ul className="max-h-64 overflow-auto">
        {matches.map(item => <li key={item.to + item.name}>
          <Link className="flex items-center justify-between gap-2 rounded-md p-2 hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
            to={item.to} onClick={() => setQuery('')}>
            <span className="min-w-0 wrap-anywhere"><span className="font-medium">{item.name}</span>{' '}
              <span className="ml-2 text-xs text-muted-foreground">{item.section}</span>
            </span>
            <ChevronRight className="h-4 w-4 shrink-0" aria-hidden="true" />
          </Link>
        </li>)}
      </ul>
    </div>}
  </div>
}
