module

meta import Sealed.Laws

#eval s!"the value is {Sealed.Counter.value (.step (.step .zero))}"
