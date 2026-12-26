from dataclasses import dataclass


@dataclass
class Input:
    question: str


@dataclass
class Output:
    answer: str


def main(input: Input) -> Output:
    return Output(answer=f"echo: {input.question}")
