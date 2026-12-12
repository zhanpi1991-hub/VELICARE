import { Route, Routes } from 'react-router-dom'
import { Layout } from './components/Layout'
import { EmptyState, LinkButton } from './components/ui'
import About from './pages/About'
import BeneficiaryPrivacy from './pages/BeneficiaryPrivacy'
import CampaignDetail from './pages/CampaignDetail'
import Donate from './pages/Donate'
import Explore from './pages/Explore'
import Impact from './pages/Impact'
import Landing from './pages/Landing'
import Organizations from './pages/Organizations'
import Settings from './pages/Settings'
import Transparency from './pages/Transparency'
import VeilId from './pages/VeilId'
import Wallet from './pages/Wallet'

function NotFound() {
  return (
    <EmptyState title="This page is veiled — or doesn't exist">
      <LinkButton to="/" className="mt-4">Back home</LinkButton>
    </EmptyState>
  )
}

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Landing />} />
        <Route path="explore" element={<Explore />} />
        <Route path="campaigns/:id" element={<CampaignDetail />} />
        <Route path="donate/:id" element={<Donate />} />
        <Route path="wallet" element={<Wallet />} />
        <Route path="veil-id" element={<VeilId />} />
        <Route path="beneficiary-privacy" element={<BeneficiaryPrivacy />} />
        <Route path="organizations" element={<Organizations />} />
        <Route path="impact" element={<Impact />} />
        <Route path="transparency" element={<Transparency />} />
        <Route path="settings" element={<Settings />} />
        <Route path="about" element={<About />} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  )
}
