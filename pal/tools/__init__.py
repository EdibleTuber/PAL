"""PAL tool implementations (Tool subclasses).

Each category of tools lives in its own module; all are re-exported here
for the agent's tool registry:
    vault.py: edit/create/move/delete/replace (read/list/search dropped in
         favor of agent_core builtins cat/ls/grep)
    research.py: propose_research, research_topic
    write_article.py: write_article
    consolidate.py: propose_consolidate, consolidate
    reorg.py: propose_reorg, propose_promote, reorg
    promote_synthesis.py: propose_promote_synthesis
    wait.py: wait_for_reindex
    scratch.py: update_scratch, add_learning (PAL overrides of framework builtins)
"""
from pal.tools.vault import (
    CreateFile,
    DeleteFile,
    EditFile,
    MoveFile,
    ReplaceInFile,
)
from pal.tools.research import ProposeResearch, ResearchTopic
from pal.tools.write_article import WriteArticle
from pal.tools.consolidate import ProposeConsolidate, Consolidate
from pal.tools.reorg import ProposeReorg, ProposePromote, Reorg
from pal.tools.promote_synthesis import PromoteSynthesisProposal
from pal.tools.wait import WaitForReindex
from pal.tools.scratch import UpdateScratch, AddLearning

__all__ = [
    "CreateFile",
    "DeleteFile",
    "EditFile",
    "MoveFile",
    "ReplaceInFile",
    "ProposeResearch",
    "ResearchTopic",
    "WriteArticle",
    "ProposeConsolidate",
    "Consolidate",
    "ProposeReorg",
    "ProposePromote",
    "Reorg",
    "PromoteSynthesisProposal",
    "WaitForReindex",
    "UpdateScratch",
    "AddLearning",
]
