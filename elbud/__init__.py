"""Elbud – Modulär marknadssimulator och budoptimerare för elmarknaden.

Syfte:
  1. Utforska och optimera budgivningsstrategier för enskilda producenter
     (från naiv P50-budgivning till matematiskt optimala, prisberoende budkurvor).
  2. Förstå och simulera hela elsystemet (SE1–SE4): vilka aktörer/kraftslag som finns,
     hur väder, temperatur, magasinsnivåer, bränslepriser och enskilda fysiska kablar
     styr vad som budas in, vilken produktion som aktiveras och vad spotpriset blir.
  3. Bygga en ren, begriplig och utbyggbar grund som börjar med Day-Ahead och håller
     vägarna öppna för Intraday, obalanshantering, batterier och stödtjänster.
"""
