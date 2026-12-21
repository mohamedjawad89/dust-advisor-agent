package dust.tools;

import java.math.BigDecimal;
import java.math.BigInteger;
import java.math.RoundingMode;

/** An exact number. Scores are compared with 0.3 and 0.6 before rounding, so binary fractions would not do. */
record Ratio(BigInteger over, BigInteger under) implements Comparable<Ratio> {
    static final Ratio ZERO = of(BigDecimal.ZERO), ONE = of(BigDecimal.ONE);

    Ratio {
        if (under.signum() == 0) {
            throw new ArithmeticException("division by zero");
        }
        if (under.signum() < 0) {
            over = over.negate();
            under = under.negate();
        }
        BigInteger common = over.gcd(under);
        over = over.divide(common);
        under = under.divide(common);
    }

    static Ratio of(BigDecimal d) {
        return d.scale() > 0 ? new Ratio(d.unscaledValue(), BigInteger.TEN.pow(d.scale())) : new Ratio(d.toBigIntegerExact(), BigInteger.ONE);
    }

    Ratio plus(Ratio o) {
        return new Ratio(over.multiply(o.under).add(o.over.multiply(under)), under.multiply(o.under));
    }

    Ratio minus(Ratio o) {
        return plus(new Ratio(o.over.negate(), o.under));
    }

    Ratio times(Ratio o) {
        return new Ratio(over.multiply(o.over), under.multiply(o.under));
    }

    Ratio dividedBy(Ratio o) {
        return new Ratio(over.multiply(o.under), under.multiply(o.over));
    }

    /** Limited to the range 0 to 1. */
    Ratio clamp() {
        return compareTo(ZERO) < 0 ? ZERO : compareTo(ONE) > 0 ? ONE : this;
    }

    BigDecimal rounded(int places) {
        return new BigDecimal(over).divide(new BigDecimal(under), places, RoundingMode.HALF_UP);
    }

    @Override
    public int compareTo(Ratio o) {
        return over.multiply(o.under).compareTo(o.over.multiply(under));
    }
}
