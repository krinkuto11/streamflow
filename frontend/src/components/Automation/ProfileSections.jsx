import { ChevronRight } from 'lucide-react'
import { cn } from '@/lib/utils'

export const profileSections = [
  { id: 'm3u_update', label: 'Playlist Updating', description: 'Refresh selected M3U playlists' },
  { id: 'stream_matching', label: 'Stream Matching', description: 'Match and validate sources' },
  { id: 'stream_checking', label: 'Stream Checking', description: 'Check quality and score streams' },
  { id: 'channel_visibility_automation', label: 'Channel Visibility', description: 'Hide and restore channels' },
]

export function ProfileSections({ sections = profileSections, active, isEnabled, onSelect }) {
  return <div role="group" aria-label="Profile sections" className={cn("grid gap-2 sm:grid-cols-2",
    sections.length === 5 ? "lg:grid-cols-3 2xl:grid-cols-5" : "lg:grid-cols-4")}>
    {sections.map(({ id, label, description, status }) => {
      const selected = id === active
      const enabled = isEnabled(id)
      return <button type="button" id={'configure-' + id} key={id}
        aria-label={'Configure ' + label} aria-pressed={selected}
        aria-controls="profile-active-settings" aria-describedby={'profile-info-' + id}
        onClick={() => onSelect(id)}
        className={cn('group flex min-w-0 cursor-pointer items-center justify-between gap-2 rounded-xl border p-3 text-left transition-colors hover:border-primary hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary sm:items-start',
          selected ? 'border-primary bg-primary/10 ring-1 ring-primary' : 'bg-card')}>
        <span className="flex min-w-0 flex-1 flex-col gap-1">
          <span className="font-semibold">{label}</span>
          <span id={'profile-info-' + id} className="flex flex-wrap items-center justify-between gap-1 text-xs sm:flex-col sm:items-start sm:gap-2">
            <span className="text-muted-foreground">{description}</span>
            <span className={cn('font-medium', enabled ? 'text-emerald-700 dark:text-emerald-400' : 'text-muted-foreground')}>
              {status ?? (enabled ? 'Enabled' : 'Disabled')}
            </span>
          </span>
        </span>
        <ChevronRight className="size-4 shrink-0 text-muted-foreground group-hover:text-foreground sm:mt-1" aria-hidden="true" />
      </button>
    })}
  </div>
}
