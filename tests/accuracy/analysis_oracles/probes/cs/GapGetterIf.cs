// Gap: a property getter holding an if. Hand: one row named after the
// property, Sign, ccn 2, spanning the property. Stock lizard 1.24.0 gives a
// row named C::if at ccn 1 and none named Sign.
public class C
{
    private int x;

    public int Sign
    {
        get
        {
            if (x > 0)
            {
                return 1;
            }
            return 0;
        }
    }
}
