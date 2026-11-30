"""Calls to AI models, always through the spend cap (app.ai.client.AIClient).

The AI scores news and explains signals. It never sizes or places an order: nothing here may
import the execution layer or write to signals.
"""
