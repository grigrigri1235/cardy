"""Core Engine for cardy: pure functions on immutable game state.

Modules:

- ``model``   - frozen data types (``Card``, ``Hand``, ``Player``, ``Table``,
  ``Deck``, ``GameState``).
- ``setup``   - ``create_game`` and ``start_game`` (build the deck, shuffle, deal).
- ``rules``   - ``handle_action`` (the rule pipeline), ``play_card``, ``next_turn``,
  ``check_end``, ``remove_player``.
- ``adapter`` - ``EngineAdapter`` and ``make_engine``: wrap the pure functions as a
  ``GameEngineProtocol`` for networking.

Every engine function takes a ``GameState`` and returns a new one. Nothing is
ever mutated, so a call that raises leaves the previous state fully intact.
"""
