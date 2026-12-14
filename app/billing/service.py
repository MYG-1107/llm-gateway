"""Transactional usage accounting, budget reservations, and idempotent request replay."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.errors import (
    BillingError,
    IdempotencyKeyAlreadyUsed,
    IdempotencyKeyConflict,
    IdempotencyRequestInProgress,
    ModelPricingNotConfigured,
    ModelPolicyViolation,
    TeamBudgetExceeded,
    TeamUsagePolicyViolation,
    TeamProviderPolicyViolation,
)
from app.billing.models import BudgetWindow, ModelPolicy, ModelPricing, UsageRecord
from app.billing.pricing import calculate_cost
from app.schemas import ChatCompletionResponse
from app.tenancy.models import Team


ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class UsageReservation:
    request_id: str
    team_id: str
    provider: str
    model: str
    reserved_cost_usd: Decimal


class UsageBillingService:
    """Reserve budgets, reconcile provider usage, and replay keyed completions.

    A row lock on the owning team serializes budget and idempotency decisions for that
    team in PostgreSQL. A unique database index remains the final guard against two
    workers creating the same team/key pair.
    """

    def __init__(
        self,
        reservation_ttl_seconds: int = 600,
        idempotency_ttl_seconds: int = 86400,
    ) -> None:
        self._reservation_ttl_seconds = reservation_ttl_seconds
        self._idempotency_ttl_seconds = idempotency_ttl_seconds

    async def _get_window(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        period_type: str,
        period_start: date,
    ) -> BudgetWindow:
        window = await session.scalar(
            select(BudgetWindow)
            .where(
                BudgetWindow.team_id == team_id,
                BudgetWindow.period_type == period_type,
                BudgetWindow.period_start == period_start,
            )
            .with_for_update()
        )
        if window is None:
            window = BudgetWindow(
                team_id=team_id,
                period_type=period_type,
                period_start=period_start,
                reserved_amount_usd=ZERO,
                spent_amount_usd=ZERO,
            )
            session.add(window)
            await session.flush()
        return window

    async def _release_expired_reservations(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        now: datetime,
    ) -> None:
        """Recover budget held by requests whose worker did not settle before its TTL."""
        expired_rows = await session.scalars(
            select(UsageRecord)
            .where(
                UsageRecord.team_id == team_id,
                UsageRecord.status == "pending",
                UsageRecord.reservation_expires_at <= now,
            )
            .with_for_update()
        )
        for usage in expired_rows:
            daily = await self._get_window(
                session,
                team_id=team_id,
                period_type="daily",
                period_start=usage.daily_period_start,
            )
            monthly = await self._get_window(
                session,
                team_id=team_id,
                period_type="monthly",
                period_start=usage.monthly_period_start,
            )
            reserved_cost = Decimal(usage.reserved_cost_usd)
            daily.reserved_amount_usd = max(
                ZERO, Decimal(daily.reserved_amount_usd) - reserved_cost
            )
            monthly.reserved_amount_usd = max(
                ZERO, Decimal(monthly.reserved_amount_usd) - reserved_cost
            )
            usage.status = "failed"
            usage.error_code = "reservation_expired"
            usage.completed_at = now

    async def _prune_expired_idempotency(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        now: datetime,
    ) -> None:
        """Delete cached response bodies and release keys after their replay window."""
        expired_rows = await session.scalars(
            select(UsageRecord)
            .where(
                UsageRecord.team_id == team_id,
                UsageRecord.idempotency_key_hash.is_not(None),
                UsageRecord.status != "pending",
                UsageRecord.idempotency_expires_at <= now,
            )
            .with_for_update()
        )
        for usage in expired_rows:
            usage.idempotency_key_hash = None
            usage.request_fingerprint = None
            usage.idempotency_expires_at = None
            usage.response_payload = None
        await session.flush()

    async def _existing_idempotent_response(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        key_hash: str,
        request_fingerprint: str,
        now: datetime,
        allowed_providers: list[str] | None = None,
        allowed_models: list[str] | None = None,
        requires_tool_calling: bool = False,
        requires_structured_outputs: bool = False,
    ) -> ChatCompletionResponse | None:
        """Return a policy-compliant replay or raise a conflict for an existing key."""
        usage = await session.scalar(
            select(UsageRecord)
            .where(
                UsageRecord.team_id == team_id,
                UsageRecord.idempotency_key_hash == key_hash,
            )
            .with_for_update()
        )
        if usage is None:
            return None

        if usage.status == "pending":
            raise IdempotencyRequestInProgress()

        expires_at = usage.idempotency_expires_at
        if expires_at is None:
            expired = True
        else:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            expired = expires_at <= now

        if expired:
            # Keep the usage audit row, but release the unique key and erase the cached
            # model response once the configured replay-retention period has elapsed.
            usage.idempotency_key_hash = None
            usage.request_fingerprint = None
            usage.idempotency_expires_at = None
            usage.response_payload = None
            await session.flush()
            return None

        if usage.request_fingerprint != request_fingerprint:
            raise IdempotencyKeyConflict()
        if usage.status == "succeeded" and usage.response_payload is not None:
            if (
                allowed_providers is not None
                and usage.provider not in allowed_providers
            ) or (
                allowed_models is not None
                and usage.model not in allowed_models
            ):
                raise TeamProviderPolicyViolation()
            policy = await session.scalar(
                select(ModelPolicy).where(
                    ModelPolicy.provider == usage.provider,
                    ModelPolicy.model == usage.model,
                )
            )
            if policy is not None and (
                not policy.is_enabled
                or (
                    policy.max_prompt_tokens is not None
                    and usage.prompt_tokens > policy.max_prompt_tokens
                )
                or (
                    policy.max_completion_tokens is not None
                    and usage.completion_tokens > policy.max_completion_tokens
                )
                or (
                    policy.max_context_tokens is not None
                    and usage.prompt_tokens + usage.completion_tokens
                    > policy.max_context_tokens
                )
                or (requires_tool_calling and not policy.supports_tool_calling)
                or (
                    requires_structured_outputs
                    and not policy.supports_structured_outputs
                )
            ):
                raise ModelPolicyViolation()
            return ChatCompletionResponse.model_validate(usage.response_payload)
        raise IdempotencyKeyAlreadyUsed()

    async def lookup_idempotency(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        key_hash: str,
        request_fingerprint: str,
        requires_tool_calling: bool = False,
        requires_structured_outputs: bool = False,
        requires_streaming: bool = False,
        estimated_input_tokens: int | None = None,
        max_output_tokens: int | None = None,
    ) -> ChatCompletionResponse | None:
        """Check a key before rate limiting; successful duplicates replay without spend."""
        now = datetime.now(timezone.utc)
        team = await session.scalar(
            select(Team).where(Team.id == team_id).with_for_update()
        )
        if team is None or not team.is_active:
            raise TeamUsagePolicyViolation()
        if (
            (estimated_input_tokens is not None and team.max_prompt_tokens is not None
             and estimated_input_tokens > team.max_prompt_tokens)
            or (max_output_tokens is not None and team.max_completion_tokens is not None
                and max_output_tokens > team.max_completion_tokens)
            or (
                estimated_input_tokens is not None
                and max_output_tokens is not None
                and team.max_context_tokens is not None
                and estimated_input_tokens + max_output_tokens > team.max_context_tokens
            )
            or (requires_streaming and not team.allow_streaming)
            or (requires_tool_calling and not team.allow_tool_calling)
            or (requires_structured_outputs and not team.allow_structured_outputs)
        ):
            raise TeamUsagePolicyViolation()
        try:
            await self._release_expired_reservations(
                session,
                team_id=team_id,
                now=now,
            )
            await self._prune_expired_idempotency(
                session,
                team_id=team_id,
                now=now,
            )
            replay = await self._existing_idempotent_response(
                session,
                team_id=team_id,
                key_hash=key_hash,
                request_fingerprint=request_fingerprint,
                now=now,
                allowed_providers=team.allowed_providers if team is not None else None,
                allowed_models=team.allowed_models if team is not None else None,
                requires_tool_calling=requires_tool_calling,
                requires_structured_outputs=requires_structured_outputs,
            )
            await session.commit()
            return replay
        except BillingError:
            await session.rollback()
            raise

    async def reserve(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        provider: str,
        model: str,
        estimated_input_tokens: int,
        max_output_tokens: int,
        routing_candidates: list[tuple[str, str]] | None = None,
        idempotency_key_hash: str | None = None,
        request_fingerprint: str | None = None,
        requires_tool_calling: bool = False,
        requires_structured_outputs: bool = False,
        requires_streaming: bool = False,
    ) -> UsageReservation | ChatCompletionResponse:
        """Reserve budget or return a completed response for a concurrent duplicate."""
        if bool(idempotency_key_hash) != bool(request_fingerprint):
            raise ValueError(
                "Idempotency key hash and request fingerprint must be provided together."
            )

        now = datetime.now(timezone.utc)
        day_start = now.date()
        month_start = day_start.replace(day=1)

        team = await session.scalar(
            select(Team).where(Team.id == team_id).with_for_update()
        )
        if team is None or not team.is_active:
            raise TeamBudgetExceeded("The team is unavailable for billing.")
        if (
            (team.max_prompt_tokens is not None
             and estimated_input_tokens > team.max_prompt_tokens)
            or (team.max_completion_tokens is not None
                and max_output_tokens > team.max_completion_tokens)
            or (
                team.max_context_tokens is not None
                and estimated_input_tokens + max_output_tokens > team.max_context_tokens
            )
            or (requires_streaming and not team.allow_streaming)
            or (requires_tool_calling and not team.allow_tool_calling)
            or (requires_structured_outputs and not team.allow_structured_outputs)
        ):
            raise TeamUsagePolicyViolation()

        await self._release_expired_reservations(
            session,
            team_id=team_id,
            now=now,
        )
        await self._prune_expired_idempotency(
            session,
            team_id=team_id,
            now=now,
        )

        if idempotency_key_hash and request_fingerprint:
            try:
                replay = await self._existing_idempotent_response(
                    session,
                    team_id=team_id,
                    key_hash=idempotency_key_hash,
                    request_fingerprint=request_fingerprint,
                    now=now,
                    allowed_providers=team.allowed_providers,
                    allowed_models=team.allowed_models,
                    requires_tool_calling=requires_tool_calling,
                    requires_structured_outputs=requires_structured_outputs,
                )
            except BillingError:
                await session.rollback()
                raise
            if replay is not None:
                await session.commit()
                return replay

        candidate_pairs = list(dict.fromkeys(routing_candidates or [(provider, model)]))
        if (provider, model) not in candidate_pairs:
            candidate_pairs.insert(0, (provider, model))
        if any(
            (
                team.allowed_providers is not None
                and candidate_provider not in team.allowed_providers
            )
            or (team.allowed_models is not None and candidate_model not in team.allowed_models)
            for candidate_provider, candidate_model in candidate_pairs
        ):
            raise TeamProviderPolicyViolation()

        # Recheck each candidate in the reservation transaction so a policy
        # update between route evaluation and billing cannot admit a stale route.
        for candidate_provider, candidate_model in candidate_pairs:
            model_policy = await session.scalar(
                select(ModelPolicy)
                .where(
                    ModelPolicy.provider == candidate_provider,
                    ModelPolicy.model == candidate_model,
                )
                .with_for_update()
            )
            if model_policy is not None and (
                not model_policy.is_enabled
                or (
                    model_policy.max_prompt_tokens is not None
                    and estimated_input_tokens > model_policy.max_prompt_tokens
                )
                or (
                    model_policy.max_completion_tokens is not None
                    and max_output_tokens > model_policy.max_completion_tokens
                )
                or (
                    model_policy.max_context_tokens is not None
                    and estimated_input_tokens + max_output_tokens
                    > model_policy.max_context_tokens
                )
                or (requires_streaming and not model_policy.supports_streaming)
                or (
                    requires_tool_calling
                    and not model_policy.supports_tool_calling
                )
                or (
                    requires_structured_outputs
                    and not model_policy.supports_structured_outputs
                )
            ):
                raise ModelPolicyViolation()

        price_snapshots: list[dict[str, str]] = []
        candidate_costs: list[Decimal] = []
        primary_input_rate: Decimal | None = None
        primary_output_rate: Decimal | None = None

        for candidate_provider, candidate_model in candidate_pairs:
            pricing = await session.scalar(
                select(ModelPricing).where(
                    ModelPricing.provider == candidate_provider,
                    ModelPricing.model == candidate_model,
                    ModelPricing.is_active.is_(True),
                )
            )
            if pricing is None:
                raise ModelPricingNotConfigured()

            input_rate = Decimal(pricing.input_price_per_million_usd)
            output_rate = Decimal(pricing.output_price_per_million_usd)
            price_snapshots.append(
                {
                    "provider": candidate_provider,
                    "model": candidate_model,
                    "input_price_per_million_usd": str(input_rate),
                    "output_price_per_million_usd": str(output_rate),
                }
            )
            candidate_costs.append(
                calculate_cost(
                    prompt_tokens=estimated_input_tokens,
                    completion_tokens=max_output_tokens,
                    input_price_per_million_usd=input_rate,
                    output_price_per_million_usd=output_rate,
                )
            )
            if (candidate_provider, candidate_model) == (provider, model):
                primary_input_rate = input_rate
                primary_output_rate = output_rate

        if primary_input_rate is None or primary_output_rate is None:
            raise ModelPricingNotConfigured()
        reserved_cost = max(candidate_costs, default=ZERO)

        daily = await self._get_window(
            session,
            team_id=team_id,
            period_type="daily",
            period_start=day_start,
        )
        monthly = await self._get_window(
            session,
            team_id=team_id,
            period_type="monthly",
            period_start=month_start,
        )

        daily_total = Decimal(daily.spent_amount_usd) + Decimal(daily.reserved_amount_usd)
        monthly_total = Decimal(monthly.spent_amount_usd) + Decimal(
            monthly.reserved_amount_usd
        )
        if team.daily_budget_usd is not None:
            if daily_total + reserved_cost > Decimal(team.daily_budget_usd):
                raise TeamBudgetExceeded()
        if team.monthly_budget_usd is not None:
            if monthly_total + reserved_cost > Decimal(team.monthly_budget_usd):
                raise TeamBudgetExceeded()

        daily.reserved_amount_usd = Decimal(daily.reserved_amount_usd) + reserved_cost
        monthly.reserved_amount_usd = Decimal(monthly.reserved_amount_usd) + reserved_cost

        request_id = str(uuid4())
        usage = UsageRecord(
            request_id=request_id,
            team_id=team_id,
            provider=provider,
            model=model,
            status="pending",
            prompt_tokens=0,
            completion_tokens=0,
            input_price_per_million_usd=primary_input_rate,
            output_price_per_million_usd=primary_output_rate,
            reserved_cost_usd=reserved_cost,
            actual_cost_usd=ZERO,
            route_pricing_snapshot=price_snapshots,
            daily_period_start=day_start,
            monthly_period_start=month_start,
            created_at=now,
            reservation_expires_at=now + timedelta(
                seconds=self._reservation_ttl_seconds
            ),
            idempotency_key_hash=idempotency_key_hash,
            request_fingerprint=request_fingerprint,
            idempotency_expires_at=(
                now + timedelta(seconds=self._idempotency_ttl_seconds)
                if idempotency_key_hash
                else None
            ),
        )
        session.add(usage)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            if idempotency_key_hash and request_fingerprint:
                replay = await self.lookup_idempotency(
                    session,
                    team_id=team_id,
                    key_hash=idempotency_key_hash,
                    request_fingerprint=request_fingerprint,
                )
                if replay is not None:
                    return replay
            raise

        return UsageReservation(
            request_id=request_id,
            team_id=team_id,
            provider=provider,
            model=model,
            reserved_cost_usd=reserved_cost,
        )

    async def record_cache_hit(
        self,
        session: AsyncSession,
        *,
        team_id: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: int,
    ) -> None:
        """Record a served cached response without reserving or charging provider budget."""
        now = datetime.now(timezone.utc)
        session.add(
            UsageRecord(
                request_id=str(uuid4()),
                team_id=team_id,
                provider=provider,
                model=model,
                status="succeeded",
                cache_hit=True,
                prompt_tokens=max(0, prompt_tokens),
                completion_tokens=max(0, completion_tokens),
                input_price_per_million_usd=ZERO,
                output_price_per_million_usd=ZERO,
                reserved_cost_usd=ZERO,
                actual_cost_usd=ZERO,
                route_pricing_snapshot=[],
                daily_period_start=now.date(),
                monthly_period_start=now.date().replace(day=1),
                latency_ms=max(0, latency_ms),
                created_at=now,
                completed_at=now,
                reservation_expires_at=now,
            )
        )
        await session.commit()

    async def settle_success(
        self,
        session: AsyncSession,
        *,
        reservation: UsageReservation,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: int,
        provider: str | None = None,
        model: str | None = None,
        response_payload: dict | None = None,
    ) -> Decimal:
        """Settle actual usage and save a successful response for keyed replay."""
        usage, daily, monthly = await self._load_pending(session, reservation)
        actual_provider = provider or usage.provider
        actual_model = model or usage.model
        snapshots = usage.route_pricing_snapshot or []
        selected_price = next(
            (
                item
                for item in snapshots
                if item["provider"] == actual_provider and item["model"] == actual_model
            ),
            None,
        )
        if selected_price is None:
            if (actual_provider, actual_model) != (usage.provider, usage.model):
                raise RuntimeError("Actual provider/model was not included in the reservation.")
            input_rate = Decimal(usage.input_price_per_million_usd)
            output_rate = Decimal(usage.output_price_per_million_usd)
        else:
            input_rate = Decimal(selected_price["input_price_per_million_usd"])
            output_rate = Decimal(selected_price["output_price_per_million_usd"])

        actual_cost = calculate_cost(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            input_price_per_million_usd=input_rate,
            output_price_per_million_usd=output_rate,
        )
        reserved_cost = Decimal(usage.reserved_cost_usd)
        daily.reserved_amount_usd = max(
            ZERO, Decimal(daily.reserved_amount_usd) - reserved_cost
        )
        monthly.reserved_amount_usd = max(
            ZERO, Decimal(monthly.reserved_amount_usd) - reserved_cost
        )
        daily.spent_amount_usd = Decimal(daily.spent_amount_usd) + actual_cost
        monthly.spent_amount_usd = Decimal(monthly.spent_amount_usd) + actual_cost

        usage.provider = actual_provider
        usage.model = actual_model
        usage.input_price_per_million_usd = input_rate
        usage.output_price_per_million_usd = output_rate
        usage.prompt_tokens = prompt_tokens
        usage.completion_tokens = completion_tokens
        usage.actual_cost_usd = actual_cost
        usage.status = "succeeded"
        usage.latency_ms = max(0, latency_ms)
        usage.completed_at = datetime.now(timezone.utc)
        if usage.idempotency_key_hash is not None:
            if response_payload is None:
                raise RuntimeError("An idempotent success must persist its response payload.")
            usage.response_payload = response_payload
        await session.commit()
        return actual_cost

    async def settle_failure(
        self,
        session: AsyncSession,
        *,
        reservation: UsageReservation,
        error_code: str,
        latency_ms: int,
    ) -> None:
        """Release reserved budget while retaining a failed-request audit row."""
        usage, daily, monthly = await self._load_pending(session, reservation)
        reserved_cost = Decimal(usage.reserved_cost_usd)
        daily.reserved_amount_usd = max(
            ZERO, Decimal(daily.reserved_amount_usd) - reserved_cost
        )
        monthly.reserved_amount_usd = max(
            ZERO, Decimal(monthly.reserved_amount_usd) - reserved_cost
        )
        usage.status = "failed"
        usage.error_code = error_code[:80]
        usage.latency_ms = max(0, latency_ms)
        usage.completed_at = datetime.now(timezone.utc)
        await session.commit()

    async def _load_pending(
        self,
        session: AsyncSession,
        reservation: UsageReservation,
    ) -> tuple[UsageRecord, BudgetWindow, BudgetWindow]:
        await session.scalar(
            select(Team).where(Team.id == reservation.team_id).with_for_update()
        )
        usage = await session.scalar(
            select(UsageRecord)
            .where(UsageRecord.request_id == reservation.request_id)
            .with_for_update()
        )
        if usage is None:
            raise RuntimeError("Usage reservation was not found.")
        if usage.status != "pending":
            raise RuntimeError("Usage reservation has already been reconciled.")

        daily = await self._get_window(
            session,
            team_id=reservation.team_id,
            period_type="daily",
            period_start=usage.daily_period_start,
        )
        monthly = await self._get_window(
            session,
            team_id=reservation.team_id,
            period_type="monthly",
            period_start=usage.monthly_period_start,
        )
        return usage, daily, monthly
