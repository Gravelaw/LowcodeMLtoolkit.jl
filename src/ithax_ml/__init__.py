"""Ithax-ML under the name it is installed by. The code itself is in `lowcodeml`, and that name keeps working.

import ithax_ml as ix

p = ix.create("titanic", task="classification")
"""

from lowcodeml import PipelineError, Project, __version__, create, databases, open, practice

__all__ = ["PipelineError", "Project", "__version__", "create", "databases", "open", "practice"]
