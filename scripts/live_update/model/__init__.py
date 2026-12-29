"""The stand-in for the models of all engines: the prompt tells it what to say and do.

``script.py`` is what a prompt asks for. ``chat.py`` (native engine), ``messages.py``
(Claude) and ``responses.py`` (Codex) each read a conversation in the form their engine
sends it and answer with the next step; ``server.py`` serves them.

It keeps nothing between two requests, like a real model: what is done, it learns from
the conversation. So a call whose result an update lost is made twice, and noticed.
"""
