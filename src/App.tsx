/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

export default function App() {
  return (
    <main className="min-h-screen bg-slate-950 text-slate-100 p-8 font-sans">
      <div className="max-w-4xl mx-auto space-y-6">
        <header className="border-b border-slate-800 pb-4">
          <h1 className="text-2xl font-semibold tracking-tight text-sky-400">
            EEG-32CH Python Desktop Host Application
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            STM32H743 + 4x ADS1299 + ESP32-C3 &middot; Python 3.11+ &middot; PyQt6 &middot; NumPy / SciPy
          </p>
        </header>

        <section className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm">
          <div className="bg-slate-900/70 border border-slate-800 rounded-lg p-4 space-y-2">
            <h2 className="font-semibold text-slate-200">Implemented Python Modules</h2>
            <ul className="space-y-1 text-slate-400 font-mono text-xs">
              <li>eeg_host/protocol/ &mdash; CRC16, 122B/32B frames, FrameParser</li>
              <li>eeg_host/core/ &mdash; SampleRingBuffer, SequenceTracker, SessionManager, Recorder, Simulator</li>
              <li>eeg_host/transport/ &mdash; SerialTransport, TcpTransport, EspHttpClient, AcquisitionWorker</li>
              <li>eeg_host/dsp/ &mdash; Stateful SciPy SOS filters, CAR, gap-safe Welch PSD</li>
              <li>eeg_host/ui/ &mdash; PyQt6 32ch Oscilloscope, Spectrum, Channel &amp; Register Dialogs</li>
            </ul>
          </div>

          <div className="bg-slate-900/70 border border-slate-800 rounded-lg p-4 space-y-2">
            <h2 className="font-semibold text-slate-200">Run Locally (Desktop)</h2>
            <pre className="bg-slate-950 border border-slate-800 rounded p-3 text-xs text-emerald-400 overflow-x-auto">
{`pip install -r requirements.txt
python3 -m unittest discover -s tests -v
python3 main.py`}
            </pre>
          </div>
        </section>
      </div>
    </main>
  );
}
