import { KeyRound, UserRound } from 'lucide-react'
import { EndpointInput } from '@/components/NetworkPrivacy.jsx'
import { Button } from '@/components/ui/button.jsx'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card.jsx'
import { Input } from '@/components/ui/input.jsx'
import { Label } from '@/components/ui/label.jsx'
import { ConnectionCheck } from './SettingsFeedback.jsx'
import { SettingField } from './SettingsFields.jsx'

export default function Connections({ draft, edit, tests, dirty, basic }) {
  const { connection: dispatcharrConfig, openstream: openstreamConfig } = draft
  const handleDispatcharrConfigChange = (field, value) => edit('connection', { [field]: value })
  const handleOpenstreamConfigChange = (field, value) => edit('openstream', { [field]: value })
  return <>
      {dispatcharrConfig &&
      <Card>
        <CardHeader>
          <CardTitle>Dispatcharr Connection</CardTitle>
          <CardDescription>
            Configure connection settings to the Dispatcharr API
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="base_url">Base URL</Label>
            <EndpointInput
              id="base_url"
              type="url"
              value={dispatcharrConfig?.base_url || ''}
              onChange={(e) => handleDispatcharrConfigChange('base_url', e.target.value)}
              placeholder="http://localhost:9191"
            />
          </div>

          <div className="space-y-2">
            <span id="authentication-mode" tabIndex={-1} className="text-sm font-medium">Authentication</span>
            <div className="grid grid-cols-2 rounded-md border bg-muted/30 p-1">
              <Button
                type="button"
                variant={(dispatcharrConfig?.auth_mode || 'credentials') === 'credentials' ? 'default' : 'ghost'}
                className="h-9"
                disabled={dispatcharrConfig?.api_key_managed_externally}
                onClick={() => handleDispatcharrConfigChange('auth_mode', 'credentials')}
              >
                <UserRound className="mr-2 h-4 w-4" />
                User / Pass
              </Button>
              <Button
                type="button"
                variant={dispatcharrConfig?.auth_mode === 'api_key' ? 'default' : 'ghost'}
                className="h-9"
                onClick={() => handleDispatcharrConfigChange('auth_mode', 'api_key')}
              >
                <KeyRound className="mr-2 h-4 w-4" />
                API Key
              </Button>
            </div>
          </div>

          {dispatcharrConfig?.auth_mode === 'api_key' ? (
            <div className="space-y-2">
              <Label htmlFor="api_key">API Key</Label>
              {dispatcharrConfig?.api_key_managed_externally && (
                <p className="text-sm text-muted-foreground">
                  Managed externally. Update DISPATCHARR_API_KEY or its secret file and restart the container if needed.
                </p>
              )}
              <Input
                id="api_key"
                type="password"
                disabled={dispatcharrConfig?.api_key_managed_externally}
                value={dispatcharrConfig?.api_key || ''}
                onChange={(e) => handleDispatcharrConfigChange('api_key', e.target.value)}
                placeholder={dispatcharrConfig?.has_api_key ? 'Enter a new API key to replace the saved key' : 'Enter API key'}
              />
            </div>
          ) : (
            <div className="space-y-2">
              <Label htmlFor="username">Username</Label>
              <Input
                id="username"
                type="text"
                value={dispatcharrConfig?.username || ''}
                onChange={(e) => handleDispatcharrConfigChange('username', e.target.value)}
                placeholder="admin"
              />
            </div>
          )}

          {dispatcharrConfig?.auth_mode !== 'api_key' && (
          <div className="space-y-2">
            <Label htmlFor="password">Password</Label>
            {dispatcharrConfig?.password_managed_externally && (
              <p className="text-sm text-muted-foreground">
                Managed externally. Update DISPATCHARR_PASS or its secret file and restart the container if needed.
              </p>
            )}
            <Input
              id="password"
              type="password"
              disabled={dispatcharrConfig?.password_managed_externally}
              value={dispatcharrConfig?.password || ''}
              onChange={(e) => handleDispatcharrConfigChange('password', e.target.value)}
              placeholder={dispatcharrConfig?.has_password ? '••••••••' : 'Enter password'}
            />
          </div>
        )}
            <details className="rounded-lg border p-3" hidden={basic}>
            <summary className="cursor-pointer text-sm font-medium">Advanced stream fetch settings</summary>
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <SettingField id="stream-fetch-page-size" label="Stream fetch page size" defaultValue={1000}
                min={100} max={10000} step={100} value={dispatcharrConfig.stream_fetch_page_size}
                onChange={value => handleDispatcharrConfigChange('stream_fetch_page_size', value)} />
              <SettingField id="stream-fetch-max-workers" label="Stream fetch max workers" defaultValue={10}
                min={1} max={20} value={dispatcharrConfig.stream_fetch_max_workers}
                onChange={value => handleDispatcharrConfigChange('stream_fetch_max_workers', value)} />
            </div>
          </details>
          <ConnectionCheck test={tests.connection} config={dispatcharrConfig} changed={dirty.includes('connection')} label="Dispatcharr" />
        </CardContent>
      </Card>}
    {openstreamConfig &&
    <Card id="openstream" tabIndex={-1}>
      <CardHeader>
        <CardTitle>OpenStream</CardTitle>
        <CardDescription>
          API key for monitoring sessions of type OpenStream. Each stream's OpenStream server is taken from its
          stream URL; the key is sent to its API. Create it in OpenStream under Settings → API Keys. Stream
          playback never needs it.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="openstream_api_key">API Key</Label>
          {openstreamConfig?.api_key_managed_externally ? (
            <p className="text-sm text-muted-foreground">
              Set by the OPENSTREAM_API_KEY environment variable (or its _FILE variant).
            </p>
          ) : (
            <div className="flex gap-2">
              <Input
                id="openstream_api_key"
                type="password"
                autoComplete="off"
                disabled={openstreamConfig.clear_api_key}
                value={openstreamConfig?.api_key || ''}
                onChange={(e) => handleOpenstreamConfigChange('api_key', e.target.value)}
                placeholder={openstreamConfig?.has_api_key ? 'Enter a new API key to replace the saved key' : 'Enter API key'}
              />
              {openstreamConfig?.has_api_key && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => edit('openstream', { api_key: '', clear_api_key: !openstreamConfig.clear_api_key })}
                >
                  {openstreamConfig?.clear_api_key ? 'Keep key' : 'Remove key'}
                </Button>
              )}
            </div>
          )}
          {openstreamConfig?.clear_api_key && (
            <p className="text-sm text-destructive">The saved key will be removed when you save.</p>
          )}
        </div>

        <div className="space-y-2">
          <Label htmlFor="openstream_test_url">Server URL (for testing)</Label>
          <EndpointInput
            id="openstream_test_url"
            type="url"
            value={openstreamConfig?.test_url || ''}
            onChange={(e) => handleOpenstreamConfigChange('test_url', e.target.value)}
            placeholder="http://openstream:6878"
          />
          <p className="text-sm text-muted-foreground">
            Only used by Test Connection. A stream URL from that server works too.
          </p>
        </div>
          <ConnectionCheck test={tests.openstream} config={openstreamConfig} changed={dirty.includes('openstream')} label="OpenStream" />
        </CardContent>
      </Card>}
  </>
}
