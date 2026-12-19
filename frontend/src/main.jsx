import { NetworkPrivacyProvider } from '@/components/NetworkPrivacy.jsx'
import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App.jsx'
import './index.css'
import { ThemeProvider } from '@/context/ThemeContext.jsx'
import { TooltipProvider } from '@/components/ui/tooltip.jsx'

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <ThemeProvider>
      <TooltipProvider>
        <BrowserRouter>
          <NetworkPrivacyProvider><App /></NetworkPrivacyProvider>
        </BrowserRouter>
      </TooltipProvider>
    </ThemeProvider>
  </React.StrictMode>
)
