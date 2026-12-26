import { NetworkPrivacyProvider } from '@/components/NetworkPrivacy.jsx'
import React from 'react'
import ReactDOM from 'react-dom/client'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import App from './App.jsx'
import './index.css'
import { ThemeProvider } from '@/context/ThemeContext.jsx'
import { TooltipProvider } from '@/components/ui/tooltip.jsx'

// A data router supports navigation blockers for in-app links and Back/Forward.
const router = createBrowserRouter([{ path: '*', element: <App /> }])

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <ThemeProvider>
      <TooltipProvider>
        <NetworkPrivacyProvider><RouterProvider router={router} /></NetworkPrivacyProvider>
      </TooltipProvider>
    </ThemeProvider>
  </React.StrictMode>
)
