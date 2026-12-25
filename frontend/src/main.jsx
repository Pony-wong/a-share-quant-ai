import React from 'react'
import { createRoot } from 'react-dom/client'
import 'katex/dist/katex.min.css'
import './styles.css'
import App from './App'

document.documentElement.dataset.theme = localStorage.getItem('asq-theme') || 'dark'
createRoot(document.getElementById('root')).render(<App />)
