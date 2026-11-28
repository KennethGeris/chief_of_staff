class OrchestrationError(RuntimeError):
    pass


class ApprovalRequiredError(OrchestrationError):
    def __init__(self, approval_id: str, action: str) -> None:
        super().__init__(f"{action} requires approval {approval_id}")
        self.approval_id = approval_id
        self.action = action


class BudgetError(OrchestrationError):
    pass


class ValidationError(OrchestrationError):
    pass
